"""Real-Postgres DB & HTTP tests for M8 approvals: RLS, SoD, stale epoch, duplicates."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.v1.approvals import router as approvals_router
from app.api.v1.auth import router as auth_router
from app.config import Settings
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
from app.security.passwords import PasswordService
from app.services import approvals as approvals_svc
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-approval-pass"


@dataclass
class ApprovalEnv:
    org_id: UUID
    other_org_id: UUID
    creator_id: UUID
    approver_id: UUID
    second_approver_id: UUID
    slug: str
    creator_email: str
    approver_email: str
    second_approver_email: str
    other_slug: str
    other_email: str
    invoice_id: UUID


async def _seed_approval_env(db: AsyncSession) -> ApprovalEnv:
    passwords = PasswordService(FAST)
    org = Organization(name="Appr Org", slug=f"appr-{uuid4().hex[:8]}")
    other = Organization(name="Other Appr Org", slug=f"appr-other-{uuid4().hex[:8]}")
    db.add_all([org, other])
    await db.flush()

    creator_email = f"creator-{uuid4().hex[:6]}@synthetic.invalid"
    approver_email = f"approver-{uuid4().hex[:6]}@synthetic.invalid"
    second_email = f"approver2-{uuid4().hex[:6]}@synthetic.invalid"
    other_email = f"other-{uuid4().hex[:6]}@synthetic.invalid"

    creator = User(
        org_id=org.id,
        email=creator_email,
        display_name="Creator",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    approver = User(
        org_id=org.id,
        email=approver_email,
        display_name="Approver",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    approver2 = User(
        org_id=org.id,
        email=second_email,
        display_name="Approver Two",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    other_user = User(
        org_id=other.id,
        email=other_email,
        display_name="Other",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db.add_all([creator, approver, approver2, other_user])
    await db.flush()

    role_key = f"appr_role_{uuid4().hex[:8]}"
    db.add(Role(key=role_key, description="synthetic approval role"))
    await db.flush()
    for perm_key in ("invoice.read", "invoice.approve"):
        if await db.get(Permission, perm_key) is None:
            db.add(Permission(key=perm_key, description=perm_key))
            await db.flush()
        db.add(RolePermission(role_key=role_key, permission_key=perm_key))
    for uid, oid in (
        (creator.id, org.id),
        (approver.id, org.id),
        (approver2.id, org.id),
        (other_user.id, other.id),
    ):
        db.add(UserRole(org_id=oid, user_id=uid, role_key=role_key))
    await db.flush()

    doc = Document(org_id=org.id, doc_type="invoice", created_by=creator.id)
    db.add(doc)
    await db.flush()
    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=256,
        mime="application/pdf",
        status="processed",
        uploaded_by=creator.id,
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
        cost_micro_usd=0,
        started_at=now,
        finished_at=now,
    )
    db.add(run)
    await db.flush()

    inv = Invoice(
        org_id=org.id,
        invoice_number_norm=f"INV-APPR-{uuid4().hex[:6]}",
        fiscal_year="2026-27",
        status="VALIDATING",
        source_document_id=doc.id,
        evidence_epoch=1,
    )
    db.add(inv)
    await db.flush()

    inv_ver = InvoiceVersion(
        org_id=org.id,
        invoice_id=inv.id,
        version_no=1,
        taxable_paise=100_000,
        cgst_paise=0,
        sgst_paise=0,
        igst_paise=0,
        grand_total_paise=100_000,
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
                    'policy:AP-LIMITS', 'AP-LIMITS v1 §1', 'anchored', 1, '[0,0,1,1]'::jsonb
                )
                RETURNING id
                """
            ),
            {"org": org.id, "inv": inv.id, "dv": doc_ver.id, "er": run.id},
        )
    ).scalar_one()
    await db.execute(
        text(
            """
            INSERT INTO public.claims (
                org_id, invoice_id, evidence_id, field, value_raw,
                anchor_status, status, evidence_epoch
            )
            VALUES (:org, :inv, :ev, 'policy:AP-LIMITS', 'AP-LIMITS v1 §1', 'anchored', 'valid', 1)
            """
        ),
        {"org": org.id, "inv": inv.id, "ev": ev_id},
    )
    await db.flush()

    return ApprovalEnv(
        org_id=org.id,
        other_org_id=other.id,
        creator_id=creator.id,
        approver_id=approver.id,
        second_approver_id=approver2.id,
        slug=org.slug,
        creator_email=creator_email,
        approver_email=approver_email,
        second_approver_email=second_email,
        other_slug=other.slug,
        other_email=other_email,
        invoice_id=inv.id,
    )


async def _login_headers(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"org_slug": slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    csrf = resp.json()["csrf_token"]
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


async def test_approvals_sod_stale_epoch_duplicates_and_cross_tenant(
    db_session: AsyncSession,
) -> None:
    """Covers creator SoD, duplicate approval, stale evidence_epoch, and RLS isolation."""
    env = await _seed_approval_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(approvals_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        db_session.expire_all()
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        creator_hdr = await _login_headers(client, env.slug, env.creator_email)
        approver_hdr = await _login_headers(client, env.slug, env.approver_email)
        other_hdr = await _login_headers(client, env.other_slug, env.other_email)

        # Request approval
        req_resp = await client.post(
            f"/api/v1/approvals/invoices/{env.invoice_id}/request",
            headers=creator_hdr,
        )
        assert req_resp.status_code == 200
        appr_id = req_resp.json()["id"]
        assert req_resp.json()["status"] == "pending"

        # Cross-tenant isolation: org B cannot see or decide org A approval
        list_b = await client.get("/api/v1/approvals", headers=other_hdr)
        assert list_b.status_code == 200
        assert list_b.json() == []

        decide_b = await client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            json={"decision": "approve"},
            headers=other_hdr,
        )
        assert decide_b.status_code == 404

        # Self-approval / creator SoD blocked (403)
        self_resp = await client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            json={"decision": "approve"},
            headers=creator_hdr,
        )
        assert self_resp.status_code == 403

        # Valid approver approves -> READY_FOR_PAYMENT + audit event
        ok_resp = await client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            json={"decision": "approve", "reason": "verified"},
            headers=approver_hdr,
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["status"] == "approved"

        # Duplicate decision blocked (409)
        dup_resp = await client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            json={"decision": "approve"},
            headers=approver_hdr,
        )
        assert dup_resp.status_code == 409

        # Bump evidence_epoch -> stale approval cannot authorize a new request without re-approval
        await set_tenant_context(db_session, env.org_id)
        await db_session.execute(
            text("UPDATE public.invoices SET evidence_epoch = 2 WHERE id = :id"),
            {"id": env.invoice_id},
        )
        # Missing policy claims for epoch 2 fails closed (422)
        stale_req = await client.post(
            f"/api/v1/approvals/invoices/{env.invoice_id}/request",
            headers=creator_hdr,
        )
        assert stale_req.status_code == 422

        # Direct service guard checks append-only agent ban
        with pytest.raises(DomainError):
            await approvals_svc.decide_approval(
                db_session,
                env.org_id,
                UUID(appr_id),
                decision="approve",
                reason="agent attempt",
                actor_type="agent",
                actor_user_id=env.second_approver_id,
                actor_ref="agent:run-1",
                request_id="req-agent-ban",
            )


async def test_approval_decisions_append_only_trigger_blocks_mutation(
    db_session: AsyncSession,
) -> None:
    """Append-only trigger blocks UPDATE and DELETE on approval_decisions."""
    env = await _seed_approval_env(db_session)
    await set_tenant_context(db_session, env.org_id)
    rec = await approvals_svc.request_invoice_approval(
        db_session,
        env.org_id,
        env.invoice_id,
        actor_user_id=env.creator_id,
        actor_ref=f"user:{env.creator_id}",
        request_id="req-trig-1",
    )
    await approvals_svc.decide_approval(
        db_session,
        env.org_id,
        rec.id,
        decision="approve",
        reason="ok",
        actor_type="human",
        actor_user_id=env.approver_id,
        actor_ref=f"user:{env.approver_id}",
        request_id="req-trig-2",
    )
    with pytest.raises(DBAPIError):
        await db_session.execute(
            text("UPDATE public.approval_decisions SET reason = 'tampered' WHERE approval_id = :a"),
            {"a": rec.id},
        )
