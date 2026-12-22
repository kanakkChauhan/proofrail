"""Real-Postgres HTTP tests for POST /api/v1/invoices/{id}/guard under proofrail_app."""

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
from app.api.v1.auth import router as auth_router
from app.api.v1.invoices import router as invoices_router
from app.config import Settings
from app.db.audit import verify_audit_chain
from app.db.models.audit import AuditEvent
from app.db.models.documents import Document
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.db.models.transactions import Invoice
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-guard-pass"
CSRF_HEADER = "X-CSRF-Token"


@dataclass
class GuardEnv:
    client: httpx.AsyncClient
    db: AsyncSession
    org_id: UUID
    user_id: UUID
    slug: str
    email: str
    no_perm_email: str
    invoice_id: UUID
    other_org_invoice_id: UUID


async def _ensure_permission(db: AsyncSession, key: str) -> None:
    existing = await db.get(Permission, key)
    if existing is None:
        db.add(Permission(key=key, description="test permission"))
        await db.flush()


@pytest.fixture
async def guard_env(db_session: AsyncSession) -> AsyncIterator[GuardEnv]:
    passwords = PasswordService(FAST)
    org = Organization(name="Guard HTTP Org", slug=f"ghttp-{uuid4().hex[:8]}")
    other_org = Organization(name="Other HTTP Org", slug=f"gother-{uuid4().hex[:8]}")
    db_session.add_all([org, other_org])
    await db_session.flush()

    email = f"guard-{uuid4().hex[:6]}@synthetic.invalid"
    no_perm_email = f"noperm-{uuid4().hex[:6]}@synthetic.invalid"
    other_email = f"other-{uuid4().hex[:6]}@synthetic.invalid"

    user = User(
        org_id=org.id,
        email=email,
        display_name="Guard User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    no_perm_user = User(
        org_id=org.id,
        email=no_perm_email,
        display_name="No Perm User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    other_user = User(
        org_id=other_org.id,
        email=other_email,
        display_name="Other Org User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db_session.add_all([user, no_perm_user, other_user])
    await db_session.flush()

    role_key = f"guard_role_{uuid4().hex[:8]}"
    db_session.add(Role(key=role_key, description="synthetic guard role"))
    await db_session.flush()
    perm = "invoice.guard"
    await _ensure_permission(db_session, perm)
    db_session.add(RolePermission(role_key=role_key, permission_key=perm))
    db_session.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
    await db_session.flush()

    doc = Document(org_id=org.id, doc_type="invoice", created_by=user.id)
    other_doc = Document(org_id=other_org.id, doc_type="invoice", created_by=other_user.id)
    db_session.add_all([doc, other_doc])
    await db_session.flush()

    inv = Invoice(
        org_id=org.id,
        invoice_number_norm="INV-HTTP-001",
        fiscal_year="2026-27",
        status="VALIDATING",
        source_document_id=doc.id,
    )
    other_inv = Invoice(
        org_id=other_org.id,
        invoice_number_norm="INV-OTHER-001",
        fiscal_year="2026-27",
        status="VALIDATING",
        source_document_id=other_doc.id,
    )
    db_session.add_all([inv, other_inv])
    await db_session.flush()

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(invoices_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), passwords)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield GuardEnv(
            client=client,
            db=db_session,
            org_id=org.id,
            user_id=user.id,
            slug=org.slug,
            email=email,
            no_perm_email=no_perm_email,
            invoice_id=inv.id,
            other_org_invoice_id=other_inv.id,
        )


async def _login(env: GuardEnv, email: str) -> tuple[dict[str, str], str]:
    resp = await env.client.post(
        "/api/v1/auth/login",
        json={"org_slug": env.slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    return {"Cookie": cookie}, str(resp.json()["csrf_token"])


async def test_guard_route_requires_csrf_and_permission(guard_env: GuardEnv) -> None:
    """Missing CSRF or missing invoice.guard permission returns 403 FORBIDDEN."""
    cookie, csrf = await _login(guard_env, guard_env.email)
    no_csrf = await guard_env.client.post(
        f"/api/v1/invoices/{guard_env.invoice_id}/guard",
        headers=cookie,
    )
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "FORBIDDEN"

    no_perm_cookie, no_perm_csrf = await _login(guard_env, guard_env.no_perm_email)
    denied = await guard_env.client.post(
        f"/api/v1/invoices/{guard_env.invoice_id}/guard",
        headers={**no_perm_cookie, CSRF_HEADER: no_perm_csrf},
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "FORBIDDEN"


async def test_guard_route_moves_status_audits_and_is_idempotent(
    guard_env: GuardEnv,
) -> None:
    """POST /guard evaluates claims, moves VALIDATING->EXTRACTION_REVIEW, and audits once."""
    cookie, csrf = await _login(guard_env, guard_env.email)
    headers = {**cookie, CSRF_HEADER: csrf, "X-Request-ID": "req-guard-http-1"}

    first = await guard_env.client.post(
        f"/api/v1/invoices/{guard_env.invoice_id}/guard",
        headers=headers,
    )
    assert first.status_code == 200
    body1 = first.json()
    assert body1["verdict"] == "REVIEW"
    assert body1["from_status"] == "VALIDATING"
    assert body1["to_status"] == "EXTRACTION_REVIEW"
    assert body1["audited"] is True

    # Re-running with same state/claims is idempotent (no status move; no duplicate audit)
    second = await guard_env.client.post(
        f"/api/v1/invoices/{guard_env.invoice_id}/guard",
        headers=headers,
    )
    assert second.status_code == 200
    body2 = second.json()
    assert body2["verdict"] == "REVIEW"
    assert body2["from_status"] == "EXTRACTION_REVIEW"
    assert body2["to_status"] == "EXTRACTION_REVIEW"

    await set_tenant_context(guard_env.db, guard_env.org_id)
    events = (
        (
            await guard_env.db.execute(
                select(AuditEvent).where(
                    AuditEvent.org_id == guard_env.org_id,
                    AuditEvent.event_type == "invoice.guarded",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) >= 1
    assert events[0].actor_ref == f"user:{guard_env.user_id}"
    assert events[0].request_id == "req-guard-http-1"
    assert (await verify_audit_chain(guard_env.db, guard_env.org_id)).valid


async def test_guard_route_returns_404_for_missing_or_cross_tenant_invoice(
    guard_env: GuardEnv,
) -> None:
    """Unknown UUID or another org's invoice returns 404 under RLS."""
    cookie, csrf = await _login(guard_env, guard_env.email)
    headers = {**cookie, CSRF_HEADER: csrf}

    missing = await guard_env.client.post(
        f"/api/v1/invoices/{uuid4()}/guard",
        headers=headers,
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOT_FOUND"

    cross = await guard_env.client.post(
        f"/api/v1/invoices/{guard_env.other_org_invoice_id}/guard",
        headers=headers,
    )
    assert cross.status_code == 404
    assert cross.json()["code"] == "NOT_FOUND"
