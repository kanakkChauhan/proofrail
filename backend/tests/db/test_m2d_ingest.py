"""Ingestion tests: real commits, real worker handler, real sandbox, in-memory object store.

Rows written here persist (audit_events is append-only); every run uses a new org slug.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db.models.documents import DocumentPage, DocumentVersion
from app.db.models.identity import Organization, User
from app.db.models.jobs import Job
from app.db.session import build_engine, build_session_factory
from app.domain.auth import Principal
from app.domain.documents import INGEST_JOB_KIND, DocumentKind
from app.domain.jobs import PermanentJobError
from app.sandbox.limits import SandboxLimits
from app.sandbox.rasterise import RasterResult, SandboxCrashError
from app.services import ingest as ingest_module
from app.services.documents import DocumentService, UploadResult
from app.services.ingest import DocumentIngestor
from app.services.jobs import ClaimedJob, JobRunner
from app.storage.object_store import InMemoryObjectStore
from tests.unit.test_sandbox_rasterise import build_pdf, png_bytes


@dataclass
class Env:
    admin: async_sessionmaker[AsyncSession]
    app: async_sessionmaker[AsyncSession]
    org_id: UUID
    principal: Principal
    store: InMemoryObjectStore
    docs: DocumentService
    runner: JobRunner
    ingestor: DocumentIngestor


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    admin_engine = build_engine()
    app_engine = build_engine(get_settings().app_database_url.get_secret_value())
    admin = build_session_factory(admin_engine)
    app = build_session_factory(app_engine)
    settings = Settings(job_lease_seconds=30, job_heartbeat_seconds=5.0)
    async with admin() as session:
        # Only this test's job may be claimable: retire ingest jobs left by earlier runs.
        await session.execute(
            text(
                "UPDATE public.jobs SET state = 'dead' "
                "WHERE kind = 'document.ingest' AND state IN ('queued', 'running')"
            )
        )
        org = Organization(name="Ingest Test Org", slug=f"ingest-{uuid4().hex[:8]}")
        session.add(org)
        await session.flush()
        user = User(
            org_id=org.id,
            email=f"user-{uuid4().hex[:6]}@synthetic.invalid",
            display_name="Uploader",
            password_hash="fake_argon2id_hash_placeholder",
            status="active",
        )
        session.add(user)
        await session.commit()
        org_id, user_id = org.id, user.id
    store = InMemoryObjectStore()
    runner = JobRunner(app, settings, "worker-test")
    ingestor = DocumentIngestor(app, settings, store)
    runner.register(INGEST_JOB_KIND, ingestor.handle)
    docs = DocumentService(settings, store, JobRunner(app, settings, "api"))
    principal = Principal(
        org_id=org_id,
        user_id=user_id,
        session_id=uuid4(),
        display_name="Uploader",
        roles=frozenset(),
        permissions=frozenset(),
        csrf_hash=b"unused",
    )
    try:
        yield Env(admin, app, org_id, principal, store, docs, runner, ingestor)
    finally:
        await app_engine.dispose()
        await admin_engine.dispose()


async def _upload(env: Env, data: bytes) -> UploadResult:
    async with env.app() as session:
        return await env.docs.upload(
            session,
            env.principal,
            data=data,
            doc_type="invoice",
            vendor_id=None,
            request_id="req-ingest",
        )


async def _version(env: Env, version_id: UUID) -> DocumentVersion:
    async with env.admin() as session:
        version = await session.get(DocumentVersion, version_id)
        assert version is not None
        return version


async def _pages(env: Env, version_id: UUID) -> list[DocumentPage]:
    async with env.admin() as session:
        stmt = (
            select(DocumentPage)
            .where(DocumentPage.document_version_id == version_id)
            .order_by(DocumentPage.page_no)
        )
        return list((await session.execute(stmt)).scalars().all())


async def _job_state(env: Env, job_id: UUID | None) -> str:
    assert job_id is not None
    async with env.admin() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        return job.state


def _claimed(env: Env, upload: UploadResult, *, attempts: int, max_attempts: int = 5) -> ClaimedJob:
    return ClaimedJob(
        job_id=upload.job_id or uuid4(),
        org_id=env.org_id,
        kind=INGEST_JOB_KIND,
        payload={"version_id": str(upload.version_id)},
        attempts=attempts,
        max_attempts=max_attempts,
    )


async def test_valid_pdf_is_processed_with_pages_words_and_blobs(env: Env) -> None:
    upload = await _upload(env, build_pdf(page_count=2))
    assert upload.created and upload.job_id is not None

    assert await env.runner.run_once() is True

    version = await _version(env, upload.version_id)
    assert (version.status, version.page_count, version.reject_reason) == ("processed", 2, None)
    pages = await _pages(env, upload.version_id)
    assert [p.page_no for p in pages] == [1, 2]
    assert (pages[0].width_px, pages[0].height_px) == (1240, 1755)
    assert isinstance(pages[0].text_words, list)
    assert {"Invoice", "INV-2026-001"} <= {w["text"] for w in pages[0].text_words}
    for page in pages:
        assert page.image_key.startswith(f"orgs/{env.org_id}/pages/{upload.version_id}/")
        assert env.store.objects[page.image_key][0].startswith(b"\x89PNG")
    assert await _job_state(env, upload.job_id) == "done"


async def test_rerunning_a_finished_job_changes_nothing(env: Env) -> None:
    upload = await _upload(env, build_pdf(page_count=2))
    assert await env.runner.run_once() is True
    before = len(await _pages(env, upload.version_id))

    await env.ingestor.handle(_claimed(env, upload, attempts=2))

    assert len(await _pages(env, upload.version_id)) == before == 2
    assert (await _version(env, upload.version_id)).status == "processed"


async def test_png_upload_is_processed_without_a_text_layer(env: Env) -> None:
    upload = await _upload(env, png_bytes())
    assert await env.runner.run_once() is True

    version = await _version(env, upload.version_id)
    assert (version.status, version.page_count) == ("processed", 1)
    pages = await _pages(env, upload.version_id)
    assert pages[0].text_words is None


async def test_corrupt_pdf_is_rejected_and_the_job_completes(env: Env) -> None:
    upload = await _upload(env, b"%PDF-1.7\n" + bytes(range(256)) * 8)
    assert await env.runner.run_once() is True

    version = await _version(env, upload.version_id)
    assert version.status == "rejected"
    assert version.reject_reason in {"unreadable", "no_pages"}
    assert await _pages(env, upload.version_id) == []
    assert await _job_state(env, upload.job_id) == "done"


async def test_pdf_with_too_many_pages_is_rejected(env: Env) -> None:
    upload = await _upload(env, build_pdf(page_count=31))
    assert await env.runner.run_once() is True

    version = await _version(env, upload.version_id)
    assert (version.status, version.reject_reason) == ("rejected", "too_many_pages")
    assert await _pages(env, upload.version_id) == []


@asynccontextmanager
async def _crashing(
    data: bytes,
    kind: DocumentKind,
    limits: SandboxLimits,
) -> AsyncIterator[RasterResult]:
    raise SandboxCrashError("exit_7")
    yield  # never reached; makes this an async generator


async def test_sandbox_crash_retries_then_rejects_on_the_final_attempt(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upload = await _upload(env, build_pdf())
    monkeypatch.setattr(ingest_module, "rasterise", _crashing)

    with pytest.raises(SandboxCrashError):
        await env.ingestor.handle(_claimed(env, upload, attempts=1))
    assert (await _version(env, upload.version_id)).status == "received"

    await env.ingestor.handle(_claimed(env, upload, attempts=5))
    version = await _version(env, upload.version_id)
    assert (version.status, version.reject_reason) == ("rejected", "sandbox_exit_7")


async def test_missing_version_and_bad_payload_are_permanent_failures(env: Env) -> None:
    ghost = ClaimedJob(
        job_id=uuid4(),
        org_id=env.org_id,
        kind=INGEST_JOB_KIND,
        payload={"version_id": str(uuid4())},
        attempts=1,
        max_attempts=5,
    )
    with pytest.raises(PermanentJobError):
        await env.ingestor.handle(ghost)

    broken = ClaimedJob(
        job_id=uuid4(),
        org_id=env.org_id,
        kind=INGEST_JOB_KIND,
        payload={"version_id": "not-a-uuid"},
        attempts=1,
        max_attempts=5,
    )
    with pytest.raises(PermanentJobError):
        await env.ingestor.handle(broken)


async def test_page_without_a_text_layer_is_stored_as_sql_null(env: Env) -> None:
    """None must be SQL NULL, not a JSON null: NULL means no text layer, [] means no words."""
    upload = await _upload(env, png_bytes())
    assert await env.runner.run_once() is True
    async with env.admin() as session:
        row = (
            await session.execute(
                text(
                    "SELECT text_words IS NULL AS is_null FROM document_pages "
                    "WHERE document_version_id = :v"
                ),
                {"v": upload.version_id},
            )
        ).one()
    assert row.is_null is True
