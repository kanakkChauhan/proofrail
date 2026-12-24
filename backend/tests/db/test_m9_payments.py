"""Real-Postgres DB & HTTP tests for M9 payments, simulated ERP, reconciliation, and audit.read."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
from app.api.v1.ops import router as ops_router
from app.api.v1.payments import router as payments_router
from app.config import Settings
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import Organization, Permission, Role, RolePermission, User, UserRole
from app.db.models.transactions import Invoice, InvoiceVersion
from app.db.models.vendors import Vendor
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.erp.simulated import SimulatedErpClient
from app.security.crypto import encrypt_account_number, resolve_aes_key
from app.security.passwords import PasswordService
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-m9-pay-pass"


@dataclass
class PayEnv:
    org_id: UUID
    other_org_id: UUID
    creator_id: UUID
    approver_id: UUID
    payer_id: UUID
    slug: str
    creator_email: str
    approver_email: str
    payer_email: str
    other_slug: str
    other_email: str
    vendor_id: UUID
    invoice_id: UUID
    approval_id: UUID
    fact_version_id: UUID
    amount_paise: int


async def _seed_payment_env(
    db: AsyncSession,
    *,
    invoice_status: str = "APPROVED",
    fact_status: str = "verified",
    approval_epoch: int = 1,
    invoice_epoch: int = 1,
    bank_change_state: str | None = None,
    bank_change_applied_at: datetime | None = None,
) -> PayEnv:
    passwords = PasswordService(FAST)
    org = Organization(name="Pay Org", slug=f"pay-{uuid4().hex[:8]}")
    other = Organization(name="Other Pay Org", slug=f"pay-other-{uuid4().hex[:8]}")
    db.add_all([org, other])
    await db.flush()

    c_email = f"creator-{uuid4().hex[:6]}@synthetic.invalid"
    a_email = f"approver-{uuid4().hex[:6]}@synthetic.invalid"
    p_email = f"payer-{uuid4().hex[:6]}@synthetic.invalid"
    o_email = f"other-{uuid4().hex[:6]}@synthetic.invalid"

    creator = User(
        org_id=org.id,
        email=c_email,
        display_name="Creator",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    approver = User(
        org_id=org.id,
        email=a_email,
        display_name="Approver",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    payer = User(
        org_id=org.id,
        email=p_email,
        display_name="Payer",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    other_user = User(
        org_id=other.id,
        email=o_email,
        display_name="Other",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db.add_all([creator, approver, payer, other_user])
    await db.flush()

    pay_role = f"pay_role_{uuid4().hex[:8]}"
    no_audit_role = f"no_audit_{uuid4().hex[:8]}"
    db.add_all([Role(key=pay_role, description="pay"), Role(key=no_audit_role, description="na")])
    await db.flush()
    for pkey in (
        "invoice.read",
        "invoice.approve",
        "payment.create",
        "payment.read",
        "payment.reconcile",
        "audit.read",
    ):
        if await db.get(Permission, pkey) is None:
            db.add(Permission(key=pkey, description=pkey))
            await db.flush()
        db.add(RolePermission(role_key=pay_role, permission_key=pkey))
    db.add(RolePermission(role_key=no_audit_role, permission_key="invoice.read"))

    for uid, oid, rkey in (
        (creator.id, org.id, no_audit_role),
        (approver.id, org.id, pay_role),
        (payer.id, org.id, pay_role),
        (other_user.id, other.id, pay_role),
    ):
        db.add(UserRole(org_id=oid, user_id=uid, role_key=rkey))
    await db.flush()

    vendor = Vendor(
        org_id=org.id,
        code=f"VP-{uuid4().hex[:6]}",
        legal_name="Pay Vendor Pvt Ltd",
        gstin=f"27{uuid4().hex[:8].upper()[:10]}1Z5",
        state_code="27",
        status="active",
    )
    db.add(vendor)
    await db.flush()

    fv_id = (
        await db.execute(
            text(
                "INSERT INTO public.fact_versions "
                "(org_id, entity_type, entity_id, fact_key, version_no, value_json, status) "
                "VALUES (:o, 'vendor_bank_account', :v, 'bank_account', 1, "
                '\'{"ifsc":"HDFC0001234"}\'::jsonb, :st) RETURNING id'
            ),
            {"o": org.id, "v": vendor.id, "st": fact_status},
        )
    ).scalar_one()

    await db.execute(
        text(
            "INSERT INTO public.vendor_bank_accounts "
            "(org_id, vendor_id, account_enc, account_hmac, account_last4, ifsc, "
            "valid_during, is_primary, fact_version_id, status) "
            "VALUES (:o, :v, :enc, :hmac, '9012', 'HDFC0001234', "
            "tstzrange(now() - interval '10 days', NULL), true, :fv, 'active')"
        ),
        {
            "o": org.id,
            "v": vendor.id,
            "enc": encrypt_account_number("123456789012", resolve_aes_key(None)),
            "hmac": b"hmac-1234567890",
            "fv": fv_id,
        },
    )

    if bank_change_state is not None:
        await db.execute(
            text(
                "INSERT INTO public.bank_change_requests "
                "(org_id, vendor_id, requested_account_enc, requested_account_hmac, "
                "requested_last4, requested_ifsc, claim_fact_version_id, state, applied_at) "
                "VALUES (:o, :v, :enc, :hmac, '9999', 'HDFC0001234', :fv, :st, :app)"
            ),
            {
                "o": org.id,
                "v": vendor.id,
                "enc": b"e",
                "hmac": b"h",
                "fv": fv_id,
                "st": bank_change_state,
                "app": bank_change_applied_at,
            },
        )

    doc = Document(org_id=org.id, doc_type="invoice", created_by=creator.id)
    db.add(doc)
    await db.flush()
    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=128,
        mime="application/pdf",
        status="processed",
        uploaded_by=creator.id,
    )
    db.add(doc_ver)
    await db.flush()
    now = datetime(2026, 12, 23, tzinfo=UTC)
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

    amount_paise = 118_000
    inv = Invoice(
        org_id=org.id,
        invoice_number_norm=f"INV-PAY-{uuid4().hex[:6]}",
        fiscal_year="2026-27",
        status=invoice_status,
        vendor_id=vendor.id,
        source_document_id=doc.id,
        evidence_epoch=invoice_epoch,
    )
    db.add(inv)
    await db.flush()
    inv_ver = InvoiceVersion(
        org_id=org.id,
        invoice_id=inv.id,
        version_no=1,
        taxable_paise=100_000,
        cgst_paise=9_000,
        sgst_paise=9_000,
        igst_paise=0,
        grand_total_paise=amount_paise,
        reason="extraction",
        extraction_run_id=run.id,
    )
    db.add(inv_ver)
    await db.flush()
    inv.current_version_id = inv_ver.id
    await db.flush()

    appr_id = (
        await db.execute(
            text(
                "INSERT INTO public.approvals (org_id, invoice_id, subject_type, "
                "subject_id, evidence_epoch, required_role, min_approvals, status, "
                "created_by) "
                "VALUES (:o, :inv, 'invoice', :inv, :ep, 'approver', 1, 'approved', :c) "
                "RETURNING id"
            ),
            {"o": org.id, "inv": inv.id, "ep": approval_epoch, "c": creator.id},
        )
    ).scalar_one()
    await db.execute(
        text(
            "INSERT INTO public.approval_decisions (org_id, approval_id, invoice_id, "
            "evidence_epoch, actor_type, actor_user_id, actor_ref, decision) "
            "VALUES (:o, :aid, :inv, :ep, 'human', :uid, :aref, 'approved')"
        ),
        {
            "o": org.id,
            "aid": appr_id,
            "inv": inv.id,
            "ep": approval_epoch,
            "uid": approver.id,
            "aref": f"user:{approver.id}",
        },
    )
    await db.flush()
    return PayEnv(
        org_id=org.id,
        other_org_id=other.id,
        creator_id=creator.id,
        approver_id=approver.id,
        payer_id=payer.id,
        slug=org.slug,
        creator_email=c_email,
        approver_email=a_email,
        payer_email=p_email,
        other_slug=other.slug,
        other_email=o_email,
        vendor_id=vendor.id,
        invoice_id=inv.id,
        approval_id=appr_id,
        fact_version_id=fv_id,
        amount_paise=amount_paise,
    )


def _build_app(db_session: AsyncSession, erp_client: SimulatedErpClient) -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(approvals_router, prefix="/api/v1")
    app.include_router(payments_router, prefix="/api/v1")
    app.include_router(ops_router, prefix="/api/v1")
    app.state.erp_client = erp_client
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    async def override_db() -> AsyncIterator[AsyncSession]:
        db_session.expire_all()
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    return app


async def _login_headers(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"org_slug": slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    csrf = resp.json()["csrf_token"]
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


async def test_e2e_approved_to_paid_verified_idempotency_rls_sod_and_audit_perm(
    db_session: AsyncSession,
) -> None:
    """E2E: APPROVED -> CONFIRMED -> PAID_VERIFIED, idempotency, RLS, SoD, audit.read."""
    env = await _seed_payment_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    erp = SimulatedErpClient(allow_fault_injection=True)
    app = _build_app(db_session, erp)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        creator_hdr = await _login_headers(client, env.slug, env.creator_email)
        approver_hdr = await _login_headers(client, env.slug, env.approver_email)
        payer_hdr = await _login_headers(client, env.slug, env.payer_email)
        other_hdr = await _login_headers(client, env.other_slug, env.other_email)

        # Dedicated audit.read permission enforced on /api/v1/ops/audit
        audit_denied = await client.get("/api/v1/ops/audit", headers=creator_hdr)
        assert audit_denied.status_code == 403
        audit_ok = await client.get("/api/v1/ops/audit", headers=payer_hdr)
        assert audit_ok.status_code == 200

        # Approver self-payment SoD blocked (403)
        sod_resp = await client.post(
            "/api/v1/payments",
            json={
                "invoice_id": str(env.invoice_id),
                "amount_paise": env.amount_paise,
                "idempotency_key": "idem-sod-1",
            },
            headers=approver_hdr,
        )
        assert sod_resp.status_code == 403

        # ERP timeout leaves payment SENT (503); retry with same key confirms -> PAID_VERIFIED
        erp.queue_fault("idem-e2e-1", "timeout")
        t_resp = await client.post(
            "/api/v1/payments",
            json={
                "invoice_id": str(env.invoice_id),
                "amount_paise": env.amount_paise,
                "idempotency_key": "idem-e2e-1",
            },
            headers=payer_hdr,
        )
        assert t_resp.status_code == 503

        ok_resp = await client.post(
            "/api/v1/payments",
            json={
                "invoice_id": str(env.invoice_id),
                "amount_paise": env.amount_paise,
                "idempotency_key": "idem-e2e-1",
            },
            headers=payer_hdr,
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["status"] == "CONFIRMED"
        pay_id = ok_resp.json()["id"]

        # Same idempotency key + same payload returns existing instruction
        same_resp = await client.post(
            "/api/v1/payments",
            json={
                "invoice_id": str(env.invoice_id),
                "amount_paise": env.amount_paise,
                "idempotency_key": "idem-e2e-1",
            },
            headers=payer_hdr,
        )
        assert same_resp.status_code == 200
        assert same_resp.json()["id"] == pay_id

        # Same idempotency key + different payload rejected (409)
        diff_resp = await client.post(
            "/api/v1/payments",
            json={
                "invoice_id": str(env.invoice_id),
                "amount_paise": env.amount_paise + 1,
                "idempotency_key": "idem-e2e-1",
            },
            headers=payer_hdr,
        )
        assert diff_resp.status_code == 409

        # Cross-tenant isolation
        other_list = await client.get("/api/v1/payments", headers=other_hdr)
        assert other_list.status_code == 200
        assert other_list.json() == []

        # Verify invoice moved to PAID_VERIFIED and payment_status_history is append-only
        await set_tenant_context(db_session, env.org_id)
        inv_status = (
            await db_session.execute(
                text("SELECT status FROM public.invoices WHERE id = :id"),
                {"id": env.invoice_id},
            )
        ).scalar_one()
        assert inv_status == "PAID_VERIFIED"

        with pytest.raises(DBAPIError):
            await db_session.execute(
                text(
                    "UPDATE public.payment_status_history SET reason = 'x' "
                    "WHERE payment_instruction_id = :p"
                ),
                {"p": UUID(pay_id)},
            )


async def test_payment_guards_unverified_cooling_off_stale_epoch_partial_and_mismatch(
    db_session: AsyncSession,
) -> None:
    """Covers unverified bank, cooling-off, stale epoch, partial confirm, mismatch."""
    env_unverified = await _seed_payment_env(db_session, fact_status="proposed")
    env_cooling = await _seed_payment_env(
        db_session,
        bank_change_state="APPLIED",
        bank_change_applied_at=datetime.now(UTC) - timedelta(hours=2),
    )
    env_stale = await _seed_payment_env(db_session, approval_epoch=1, invoice_epoch=2)
    env_mismatch = await _seed_payment_env(db_session)
    env_partial = await _seed_payment_env(db_session)

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    erp = SimulatedErpClient(allow_fault_injection=True)
    app = _build_app(db_session, erp)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for env, key in (
            (env_unverified, "idem-unv-1"),
            (env_cooling, "idem-cool-1"),
            (env_stale, "idem-stale-1"),
        ):
            hdr = await _login_headers(client, env.slug, env.payer_email)
            resp = await client.post(
                "/api/v1/payments",
                json={
                    "invoice_id": str(env.invoice_id),
                    "amount_paise": env.amount_paise,
                    "idempotency_key": key,
                },
                headers=hdr,
            )
            assert resp.status_code == 409

        # Read-back mismatch -> FAILED + invoice EXCEPTION
        erp.queue_fault("idem-mis-1", "readback_mismatch")
        mis_hdr = await _login_headers(client, env_mismatch.slug, env_mismatch.payer_email)
        mis_resp = await client.post(
            "/api/v1/payments",
            json={
                "invoice_id": str(env_mismatch.invoice_id),
                "amount_paise": env_mismatch.amount_paise,
                "idempotency_key": "idem-mis-1",
            },
            headers=mis_hdr,
        )
        assert mis_resp.status_code == 200
        assert mis_resp.json()["status"] == "FAILED"
        await set_tenant_context(db_session, env_mismatch.org_id)
        mis_inv = (
            await db_session.execute(
                text("SELECT status FROM public.invoices WHERE id = :id"),
                {"id": env_mismatch.invoice_id},
            )
        ).scalar_one()
        assert mis_inv == "EXCEPTION"

        # Partial confirm -> stays SENT, reconcile finds still_pending=1
        erp.queue_fault("idem-part-1", "partial_confirm")
        part_hdr = await _login_headers(client, env_partial.slug, env_partial.payer_email)
        part_resp = await client.post(
            "/api/v1/payments",
            json={
                "invoice_id": str(env_partial.invoice_id),
                "amount_paise": env_partial.amount_paise,
                "idempotency_key": "idem-part-1",
            },
            headers=part_hdr,
        )
        assert part_resp.status_code == 200
        assert part_resp.json()["status"] == "SENT"

        rec_resp = await client.post(
            "/api/v1/payments/reconcile?timeout_seconds=0",
            headers=part_hdr,
        )
        assert rec_resp.status_code == 200
        assert rec_resp.json()["still_pending"] == 1
