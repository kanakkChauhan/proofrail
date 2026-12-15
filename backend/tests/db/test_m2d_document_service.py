"""DocumentService tests against real Postgres (savepoint fixture) and a fake object store."""

import hashlib
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.audit import verify_audit_chain
from app.db.models.audit import AuditEvent
from app.db.models.documents import Document, DocumentVersion
from app.db.models.identity import Organization, User
from app.db.repositories import documents as documents_repo
from app.db.session import build_engine, build_session_factory, set_tenant_context
from app.domain.auth import Principal
from app.domain.documents import build_raw_key
from app.domain.errors import (
    DependencyUnavailableError,
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
    ValidationError,
)
from app.services.documents import DocumentService, UploadResult
from app.services.jobs import JobRunner
from app.storage.object_store import InMemoryObjectStore, ObjectStoreUnavailableError
from tests.unit.test_sandbox_rasterise import build_pdf


class FailingStore(InMemoryObjectStore):
    """Object store whose writes always fail."""

    async def put(self, key: str, data: bytes, *, content_type: str) -> None:
        raise ObjectStoreUnavailableError("down")


@dataclass
class Env:
    service: DocumentService
    store: InMemoryObjectStore
    db: AsyncSession
    org: Organization
    user: User
    principal: Principal
    settings: Settings


async def _setup(
    db: AsyncSession,
    *,
    store: InMemoryObjectStore | None = None,
    **overrides: Any,
) -> Env:
    org = Organization(name="Doc Test Org", slug=f"docs-{uuid4().hex[:8]}")
    db.add(org)
    await db.flush()
    user = User(
        org_id=org.id,
        email=f"user-{uuid4().hex[:6]}@synthetic.invalid",
        display_name="Uploader",
        password_hash="fake_argon2id_hash_placeholder",
        status="active",
    )
    db.add(user)
    await db.flush()
    await db.execute(text("SET LOCAL ROLE proofrail_app"))
    settings = Settings(**overrides)
    fake_store = store if store is not None else InMemoryObjectStore()
    jobs = JobRunner(build_session_factory(build_engine()), settings, "api")
    principal = Principal(
        org_id=org.id,
        user_id=user.id,
        session_id=uuid4(),
        display_name="Uploader",
        roles=frozenset(),
        permissions=frozenset(),
        csrf_hash=b"unused",
    )
    service = DocumentService(settings, fake_store, jobs)
    return Env(service, fake_store, db, org, user, principal, settings)


async def _upload(
    env: Env,
    data: bytes,
    *,
    doc_type: str = "invoice",
    vendor_id: UUID | None = None,
) -> UploadResult:
    return await env.service.upload(
        env.db,
        env.principal,
        data=data,
        doc_type=doc_type,
        vendor_id=vendor_id,
        request_id="req-test",
    )


async def _count(env: Env, model: Any) -> int:
    await set_tenant_context(env.db, env.org.id)
    return int((await env.db.execute(select(func.count()).select_from(model))).scalar_one())


async def _job_rows(env: Env) -> list[Any]:
    await set_tenant_context(env.db, env.org.id)
    stmt = text("SELECT kind, state, payload, dedupe_key FROM public.jobs WHERE org_id = :o")
    return list((await env.db.execute(stmt, {"o": env.org.id})).all())


async def test_upload_creates_document_version_job_audit_and_blob(db_session: AsyncSession) -> None:
    env = await _setup(db_session)
    data = build_pdf()
    result = await _upload(env, data)

    assert result.created is True
    assert result.job_id is not None
    digest = hashlib.sha256(data).digest()
    key = build_raw_key(env.settings.s3_raw_key_template, env.org.id, digest.hex())
    assert env.store.objects[key] == (data, "application/pdf")

    await set_tenant_context(db_session, env.org.id)
    version = (await db_session.execute(select(DocumentVersion))).scalar_one()
    assert version.id == result.version_id
    assert version.document_id == result.document_id
    assert (version.status, version.version_no, version.mime) == ("received", 1, "application/pdf")
    assert bytes(version.sha256) == digest
    assert version.size_bytes == len(data)
    assert version.storage_key == key
    assert version.uploaded_by == env.user.id

    document = (await db_session.execute(select(Document))).scalar_one()
    assert document.current_version_id == version.id
    assert document.created_by == env.user.id
    assert document.doc_type == "invoice"

    jobs = await _job_rows(env)
    assert len(jobs) == 1
    assert (jobs[0].kind, jobs[0].state, jobs[0].dedupe_key) == (
        "document.ingest",
        "queued",
        str(version.id),
    )
    assert jobs[0].payload == {"version_id": str(version.id)}

    events = await db_session.execute(select(AuditEvent).where(AuditEvent.org_id == env.org.id))
    assert [e.event_type for e in events.scalars().all()] == ["document.uploaded"]
    assert (await verify_audit_chain(db_session, env.org.id)).valid


async def test_duplicate_upload_returns_the_existing_version(db_session: AsyncSession) -> None:
    env = await _setup(db_session)
    data = build_pdf()
    first = await _upload(env, data)
    second = await _upload(env, data)

    assert second.created is False
    assert second.job_id is None
    assert (second.document_id, second.version_id) == (first.document_id, first.version_id)
    assert await _count(env, Document) == 1
    assert await _count(env, DocumentVersion) == 1
    assert len(await _job_rows(env)) == 1
    assert len(env.store.objects) == 1


@pytest.mark.parametrize(
    ("data", "doc_type", "overrides", "error"),
    [
        (b"MZ not a supported document", "invoice", {}, UnsupportedMediaTypeError),
        (b"", "invoice", {}, ValidationError),
        (build_pdf(), "invoice", {"max_upload_bytes": 100}, PayloadTooLargeError),
        (build_pdf(), "email", {}, ValidationError),
    ],
    ids=["unsupported-type", "empty", "too-large", "bad-doc-type"],
)
async def test_invalid_uploads_store_nothing(
    db_session: AsyncSession,
    data: bytes,
    doc_type: str,
    overrides: dict[str, Any],
    error: type[Exception],
) -> None:
    env = await _setup(db_session, **overrides)
    with pytest.raises(error):
        await _upload(env, data, doc_type=doc_type)
    assert env.store.objects == {}
    assert await _count(env, Document) == 0
    assert await _job_rows(env) == []


async def test_unknown_vendor_is_rejected_before_storing(db_session: AsyncSession) -> None:
    env = await _setup(db_session)
    with pytest.raises(ValidationError) as excinfo:
        await _upload(env, build_pdf(), vendor_id=uuid4())
    assert excinfo.value.details["reason"] == "unknown_vendor"
    assert env.store.objects == {}


async def test_storage_failure_creates_no_rows(db_session: AsyncSession) -> None:
    env = await _setup(db_session, store=FailingStore())
    with pytest.raises(DependencyUnavailableError):
        await _upload(env, build_pdf())
    assert await _count(env, Document) == 0
    assert await _count(env, DocumentVersion) == 0
    assert await _job_rows(env) == []


async def test_concurrent_duplicate_falls_back_to_the_existing_version(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = await _setup(db_session)
    data = build_pdf()
    first = await _upload(env, data)

    real = documents_repo.get_version_by_sha
    calls = {"n": 0}

    async def flaky(session: AsyncSession, org_id: UUID, sha256: bytes) -> DocumentVersion | None:
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # simulates losing the race: the first check sees nothing
        return await real(session, org_id, sha256)

    monkeypatch.setattr(documents_repo, "get_version_by_sha", flaky)
    second = await _upload(env, data)

    assert second.created is False
    assert second.version_id == first.version_id
    assert calls["n"] == 2
    assert await _count(env, DocumentVersion) == 1
