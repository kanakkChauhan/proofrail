"""Real-Postgres DB & HTTP tests for M8 ops summary, audit timeline, claims, and /readyz."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.v1.auth import router as auth_router
from app.api.v1.invoices import router as invoices_router
from app.api.v1.ops import router as ops_router
from app.config import Settings
from app.db.audit import append_audit_event
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.db.models.transactions import Invoice, InvoiceVersion
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.main import readyz
from app.observability import RequestMetrics, RequestObservabilityMiddleware
from app.security.passwords import PasswordService
from app.services import policies as policies_svc
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-ops-pass"


@dataclass
class OpsEnv:
    org_id: UUID
    other_org_id: UUID
    user_id: UUID
    slug: str
    email: str
    other_slug: str
    other_email: str
    invoice_id: UUID
    claim_id: UUID


async def _seed_ops_env(db: AsyncSession) -> OpsEnv:
    passwords = PasswordService(FAST)
    org = Organization(name="Ops Org", slug=f"ops-{uuid4().hex[:8]}")
    other = Organization(name="Other Ops Org", slug=f"ops-other-{uuid4().hex[:8]}")
    db.add_all([org, other])
    await db.flush()

    email = f"ops-{uuid4().hex[:6]}@synthetic.invalid"
    other_email = f"ops-other-{uuid4().hex[:6]}@synthetic.invalid"
    user = User(
        org_id=org.id,
        email=email,
        display_name="Ops Reviewer",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    other_user = User(
        org_id=other.id,
        email=other_email,
        display_name="Other Reviewer",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db.add_all([user, other_user])
    await db.flush()

    role_key = f"ops_role_{uuid4().hex[:8]}"
    db.add(Role(key=role_key, description="synthetic ops role"))
    await db.flush()
    for perm_name, perm_desc in (
        ("invoice.read", "read invoices"),
        ("audit.read", "read audit events"),
    ):
        if await db.get(Permission, perm_name) is None:
            db.add(Permission(key=perm_name, description=perm_desc))
            await db.flush()
        db.add(RolePermission(role_key=role_key, permission_key=perm_name))
    db.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
    db.add(UserRole(org_id=other.id, user_id=other_user.id, role_key=role_key))
    await db.flush()

    doc = Document(org_id=org.id, doc_type="invoice", created_by=user.id)
    db.add(doc)
    await db.flush()
    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=512,
        mime="application/pdf",
        status="processed",
        uploaded_by=user.id,
    )
    db.add(doc_ver)
    await db.flush()

    now = datetime(2026, 12, 22, tzinfo=UTC)
    run = ExtractionRun(
        org_id=org.id,
        document_version_id=doc_ver.id,
        schema_version="v1",
        strategy="text_layer",
        result={"fields": []},
        risk_tier="AUTO",
        status="succeeded",
        cost_micro_usd=420,
        started_at=now,
        finished_at=now,
    )
    db.add(run)
    await db.flush()

    inv = Invoice(
        org_id=org.id,
        invoice_number_norm=f"INV-OPS-{uuid4().hex[:6]}",
        fiscal_year="2026-27",
        status="VALIDATING",
        source_document_id=doc.id,
        evidence_epoch=2,
    )
    db.add(inv)
    await db.flush()

    inv_ver = InvoiceVersion(
        org_id=org.id,
        invoice_id=inv.id,
        version_no=1,
        taxable_paise=250_000,
        cgst_paise=0,
        sgst_paise=0,
        igst_paise=0,
        grand_total_paise=250_000,
        reason="extraction",
        extraction_run_id=run.id,
    )
    db.add(inv_ver)
    await db.flush()
    inv.current_version_id = inv_ver.id
    await db.flush()

    ev_id = (
        await db.execute(
            text(
                """
                INSERT INTO public.evidence (
                    org_id, invoice_id, document_version_id, extraction_run_id,
                    field, raw_text, anchor_status, page_no, box
                )
                VALUES (
                    :org, :inv, :dv, :er,
                    'grand_total', '2500.00', 'anchored', 1, '[0.1,0.2,0.4,0.3]'::jsonb
                )
                RETURNING id
                """
            ),
            {"org": org.id, "inv": inv.id, "dv": doc_ver.id, "er": run.id},
        )
    ).scalar_one()
    claim_id = (
        await db.execute(
            text(
                """
                INSERT INTO public.claims (
                    org_id, invoice_id, evidence_id, field, value_raw,
                    anchor_status, status, evidence_epoch
                )
                VALUES (:org, :inv, :ev, 'grand_total', '2500.00', 'anchored', 'valid', 2)
                RETURNING id
                """
            ),
            {"org": org.id, "inv": inv.id, "ev": ev_id},
        )
    ).scalar_one()

    await set_tenant_context(db, org.id)
    await policies_svc.publish_policy_document(
        db,
        org.id,
        code="AP-OPS",
        title="Ops Policy",
        body_text="# Limits\nInvoices up to INR 50,000 require one approver.\n",
        rules_json={
            "approval_tiers": [
                {
                    "min_paise": 0,
                    "max_paise": 5_000_000,
                    "required_role": "approver",
                    "min_approvals": 1,
                }
            ]
        },
    )
    await append_audit_event(
        db,
        org_id=org.id,
        event_type="invoice.extracted",
        actor_ref="system:test",
        subject_type="invoice",
        subject_id=inv.id,
        payload={"invoice_id": str(inv.id)},
        request_id="req-ops-seed",
        created_at=now,
    )
    await db.flush()

    return OpsEnv(
        org_id=org.id,
        other_org_id=other.id,
        user_id=user.id,
        slug=org.slug,
        email=email,
        other_slug=other.slug,
        other_email=other_email,
        invoice_id=inv.id,
        claim_id=claim_id,
    )


async def test_ops_summary_audit_claims_and_readyz_with_tenant_isolation(
    db_session: AsyncSession,
) -> None:
    """Ops summary, audit timeline, claims, and /readyz work under RLS with tenant isolation."""
    env = await _seed_ops_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.state.metrics = RequestMetrics()
    app.add_middleware(RequestObservabilityMiddleware, metrics=app.state.metrics)
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(invoices_router, prefix="/api/v1")
    app.include_router(ops_router, prefix="/api/v1")
    app.add_api_route("/readyz", readyz, methods=["GET"])

    @asynccontextmanager
    async def session_factory() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.state.session_factory = session_factory

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # /readyz returns 200 with x-request-id
        r_ready = await client.get("/readyz")
        assert r_ready.status_code == 200
        assert r_ready.json() == {"status": "ready", "database": "ok"}
        assert r_ready.headers.get("x-request-id")

        # Login org A
        login_a = await client.post(
            "/api/v1/auth/login",
            json={"org_slug": env.slug, "email": env.email, "password": SAMPLE},
        )
        assert login_a.status_code == 200
        cookie_a = {"Cookie": login_a.headers.get_list("set-cookie")[0].split(";", 1)[0]}

        # Claims endpoint returns epoch + anchored claim
        claims_resp = await client.get(
            f"/api/v1/invoices/{env.invoice_id}/claims",
            headers=cookie_a,
        )
        assert claims_resp.status_code == 200
        claims_data = claims_resp.json()
        assert claims_data["evidence_epoch"] == 2
        assert len(claims_data["claims"]) == 1
        assert claims_data["claims"][0]["claim_id"] == str(env.claim_id)
        assert claims_data["claims"][0]["anchor_status"] == "anchored"

        # Ops summary reflects org A counts, AI cost, and valid audit chain
        summary_a = await client.get("/api/v1/ops/summary", headers=cookie_a)
        assert summary_a.status_code == 200
        s_data = summary_a.json()
        assert s_data["invoices_by_status"]["VALIDATING"] == 1
        assert s_data["active_policy_count"] == 1
        assert s_data["total_ai_cost_micro_usd"] == 420
        assert s_data["audit_chain_valid"] is True
        assert s_data["http_metrics"]["total_requests"] >= 3

        # Audit timeline filters by subject_id
        audit_a = await client.get(
            "/api/v1/ops/audit",
            params={"subject_id": str(env.invoice_id)},
            headers=cookie_a,
        )
        assert audit_a.status_code == 200
        assert any(ev["event_type"] == "invoice.extracted" for ev in audit_a.json())

        # Login org B -> sees zero org A invoices/policies/claims
        login_b = await client.post(
            "/api/v1/auth/login",
            json={"org_slug": env.other_slug, "email": env.other_email, "password": SAMPLE},
        )
        assert login_b.status_code == 200
        cookie_b = {"Cookie": login_b.headers.get_list("set-cookie")[0].split(";", 1)[0]}

        claims_b = await client.get(
            f"/api/v1/invoices/{env.invoice_id}/claims",
            headers=cookie_b,
        )
        assert claims_b.status_code == 404

        summary_b = await client.get("/api/v1/ops/summary", headers=cookie_b)
        assert summary_b.status_code == 200
        assert summary_b.json()["invoices_by_status"] == {}
        assert summary_b.json()["active_policy_count"] == 0
        assert summary_b.json()["total_ai_cost_micro_usd"] == 0
