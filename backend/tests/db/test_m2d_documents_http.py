"""HTTP tests for the document routes (savepoint fixture, in-memory object store)."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.middleware import ContentLengthLimitMiddleware
from app.api.v1.auth import router as auth_router
from app.api.v1.documents import router as documents_router
from app.config import Settings
from app.db.models.identity import Organization, Role, User, UserRole
from app.db.repositories import documents as documents_repo
from app.db.session import build_engine, build_session_factory
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services.auth import AuthService
from app.services.documents import DocumentService
from app.services.jobs import JobRunner
from app.storage.object_store import InMemoryObjectStore
from tests.unit.test_sandbox_rasterise import build_pdf

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-sample-value"
CSRF_HEADER = "X-CSRF-Token"
LIMIT_BYTES = 50_000


@dataclass
class Env:
    client: httpx.AsyncClient
    slug: str
    email: str
    email_without_permissions: str
    store: InMemoryObjectStore
    other_tenant_document_id: UUID


async def _make_user(
    db: AsyncSession,
    passwords: PasswordService,
    org: Organization,
    role_key: str | None,
) -> str:
    email = f"user-{uuid4().hex[:6]}@synthetic.invalid"
    user = User(
        org_id=org.id,
        email=email,
        display_name="HTTP User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db.add(user)
    await db.flush()
    if role_key is not None:
        db.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
        await db.flush()
    return email


@pytest.fixture
async def env(db_session: AsyncSession) -> AsyncIterator[Env]:
    passwords = PasswordService(FAST)
    org = Organization(name="Doc HTTP Org", slug=f"dochttp-{uuid4().hex[:8]}")
    other_org = Organization(name="Other Org", slug=f"other-{uuid4().hex[:8]}")
    db_session.add_all([org, other_org])
    await db_session.flush()

    role_key = (await db_session.execute(select(Role.key).limit(1))).scalar_one_or_none()
    if role_key is None:
        role_key = f"role_{uuid4().hex[:8]}"
        db_session.add(Role(key=role_key, description="synthetic"))
        await db_session.flush()
    for permission in ("document.upload", "document.read"):
        await db_session.execute(
            text(
                "INSERT INTO public.permissions (key, description) VALUES (:k, 'synthetic') "
                "ON CONFLICT DO NOTHING"
            ),
            {"k": permission},
        )
        await db_session.execute(
            text(
                "INSERT INTO public.role_permissions (role_key, permission_key) "
                "VALUES (:r, :p) ON CONFLICT DO NOTHING"
            ),
            {"r": role_key, "p": permission},
        )
    email = await _make_user(db_session, passwords, org, role_key)
    email_plain = await _make_user(db_session, passwords, org, None)
    other_email = await _make_user(db_session, passwords, other_org, None)
    other_user = (
        await db_session.execute(select(User).where(User.email == other_email))
    ).scalar_one()
    other_version = await documents_repo.create_document_with_version(
        db_session,
        org_id=other_org.id,
        doc_type="invoice",
        vendor_id=None,
        created_by=other_user.id,
        storage_key="orgs/other/raw/key",
        sha256=b"\x01" * 32,
        size_bytes=10,
        mime="application/pdf",
    )
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    settings = Settings()
    store = InMemoryObjectStore()
    app = FastAPI()
    app.add_middleware(
        ContentLengthLimitMiddleware,
        max_bytes=LIMIT_BYTES,
        path_prefix="/api/v1/documents",
    )
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(documents_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(settings, passwords)
    app.state.document_service = DocumentService(
        settings,
        store,
        JobRunner(build_session_factory(build_engine()), settings, "api"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield Env(
            client=client,
            slug=org.slug,
            email=email,
            email_without_permissions=email_plain,
            store=store,
            other_tenant_document_id=other_version.document_id,
        )


async def _login(env: Env, email: str) -> tuple[dict[str, str], str]:
    resp = await env.client.post(
        "/api/v1/auth/login",
        json={"org_slug": env.slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = {"Cookie": resp.headers.get_list("set-cookie")[0].split(";", 1)[0]}
    return cookie, resp.json()["csrf_token"]


async def _upload(
    env: Env,
    cookie: dict[str, str],
    csrf: str | None,
    data: bytes,
    doc_type: str = "invoice",
) -> httpx.Response:
    headers = dict(cookie)
    if csrf is not None:
        headers[CSRF_HEADER] = csrf
    return await env.client.post(
        "/api/v1/documents",
        files={"file": ("ignored-name.pdf", data, "application/octet-stream")},
        data={"doc_type": doc_type},
        headers=headers,
    )


async def test_upload_then_duplicate_then_status(env: Env) -> None:
    cookie, csrf = await _login(env, env.email)
    data = build_pdf()

    first = await _upload(env, cookie, csrf, data)
    assert first.status_code == 202
    body = first.json()
    assert body["duplicate"] is False
    assert body["job_id"] is not None

    second = await _upload(env, cookie, csrf, data)
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["document_id"] == body["document_id"]
    assert second.json()["job_id"] is None
    assert len(env.store.objects) == 1

    status = await env.client.get(f"/api/v1/documents/{body['document_id']}", headers=cookie)
    assert status.status_code == 200
    doc = status.json()
    assert doc["doc_type"] == "invoice"
    assert doc["current_version"]["status"] == "received"
    assert doc["current_version"]["id"] == body["version_id"]
    assert doc["pages"] == []


async def test_csrf_is_required_for_upload(env: Env) -> None:
    cookie, csrf = await _login(env, env.email)
    missing = await _upload(env, cookie, None, build_pdf())
    assert missing.status_code == 403
    assert missing.json()["code"] == "FORBIDDEN"
    wrong = await _upload(env, cookie, "x" * 43, build_pdf())
    assert wrong.status_code == 403
    assert env.store.objects == {}


async def test_unsupported_file_type_is_415(env: Env) -> None:
    cookie, csrf = await _login(env, env.email)
    resp = await _upload(env, cookie, csrf, b"MZ definitely not a document")
    assert resp.status_code == 415
    assert resp.json()["code"] == "UNSUPPORTED_MEDIA_TYPE"
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert env.store.objects == {}


async def test_upload_without_a_session_is_401(env: Env) -> None:
    resp = await _upload(env, {}, None, build_pdf())
    assert resp.status_code == 401
    assert resp.json()["code"] == "UNAUTHENTICATED"


async def test_user_without_permissions_is_403(env: Env) -> None:
    cookie, csrf = await _login(env, env.email_without_permissions)
    resp = await _upload(env, cookie, csrf, build_pdf())
    assert resp.status_code == 403
    read = await env.client.get(f"/api/v1/documents/{uuid4()}", headers=cookie)
    assert read.status_code == 403


async def test_declared_oversize_body_is_413_before_parsing(env: Env) -> None:
    big = build_pdf() + b"0" * (LIMIT_BYTES + 10_000)
    resp = await _upload(env, {}, None, big)
    assert resp.status_code == 413
    assert resp.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert env.store.objects == {}


async def test_unknown_and_other_tenant_documents_are_404(env: Env) -> None:
    cookie, _csrf = await _login(env, env.email)
    unknown = await env.client.get(f"/api/v1/documents/{uuid4()}", headers=cookie)
    assert unknown.status_code == 404
    other = await env.client.get(
        f"/api/v1/documents/{env.other_tenant_document_id}",
        headers=cookie,
    )
    assert other.status_code == 404
    assert other.json()["code"] == "NOT_FOUND"
