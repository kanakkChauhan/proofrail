"""Real-Postgres DB & concurrency tests for D-025 control hardening."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.v1.approvals import router as approvals_router
from app.api.v1.auth import router as auth_router
from app.api.v1.bank_changes import router as bank_changes_router
from app.config import Settings, get_settings
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import Organization, Permission, Role, RolePermission, User, UserRole
from app.db.models.transactions import Invoice, InvoiceVersion
from app.db.models.vendors import Vendor, VendorContact
from app.db.session import build_engine, build_session_factory, set_tenant_context
from app.domain.errors import DomainError, VersionConflictError
from app.erp.simulated import ErpReadback, SimulatedErpClient
from app.security.crypto import encrypt_account_number, resolve_aes_key
from app.security.passwords import PasswordService
from app.services import payments as payments_svc
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-d025-pass"


async def _login_headers(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"org_slug": slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    csrf = resp.json()["csrf_token"]
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


async def test_d025_bank_change_code_omitted_requester_confirm_and_bound_approvals(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify code omission, confirm SoD, bound approval & non-reuse, no plaintext."""
    passwords = PasswordService(FAST)
    org = Organization(name="D025 BCR Org", slug=f"d025-bcr-{uuid4().hex[:8]}")
    db_session.add(org)
    await db_session.flush()

    req_email = f"d25-req-{uuid4().hex[:6]}@synthetic.invalid"
    ctrl_email = f"d25-ctrl-{uuid4().hex[:6]}@synthetic.invalid"
    appr_email = f"d25-appr-{uuid4().hex[:6]}@synthetic.invalid"
    requester = User(
        org_id=org.id,
        email=req_email,
        display_name="Req",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    controller = User(
        org_id=org.id,
        email=ctrl_email,
        display_name="Ctrl",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    approver_only = User(
        org_id=org.id,
        email=appr_email,
        display_name="Appr",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db_session.add_all([requester, controller, approver_only])
    await db_session.flush()

    perm_role = f"d25_bcr_{uuid4().hex[:8]}"
    for rkey in (perm_role, "approver", "controller"):
        if await db_session.get(Role, rkey) is None:
            db_session.add(Role(key=rkey, description=rkey))
            await db_session.flush()
    for pkey in (
        "invoice.read",
        "bank_change.read",
        "bank_change.create",
        "bank_change.verify",
        "bank_change.apply",
        "bank_change.reject",
    ):
        if await db_session.get(Permission, pkey) is None:
            db_session.add(Permission(key=pkey, description=pkey))
            await db_session.flush()
        db_session.add(RolePermission(role_key=perm_role, permission_key=pkey))

    for u in (requester, controller, approver_only):
        db_session.add(UserRole(org_id=org.id, user_id=u.id, role_key=perm_role))
        await db_session.execute(
            text(
                "INSERT INTO public.approval_limits (org_id, user_id, limit_paise, valid_during) "
                "VALUES (:o, :u, 10000000, tstzrange(now() - interval '1 day', NULL))"
            ),
            {"o": org.id, "u": u.id},
        )
    db_session.add_all(
        [
            UserRole(org_id=org.id, user_id=requester.id, role_key="controller"),
            UserRole(org_id=org.id, user_id=controller.id, role_key="controller"),
            UserRole(org_id=org.id, user_id=approver_only.id, role_key="approver"),
        ]
    )

    v1 = Vendor(
        org_id=org.id,
        code=f"V1-{uuid4().hex[:6]}",
        legal_name="V1 Pvt",
        gstin=f"27{uuid4().hex[:8].upper()[:10]}1Z5",
        state_code="27",
        status="active",
    )
    v2 = Vendor(
        org_id=org.id,
        code=f"V2-{uuid4().hex[:6]}",
        legal_name="V2 Pvt",
        gstin=f"27{uuid4().hex[:8].upper()[:10]}1Z5",
        state_code="27",
        status="active",
    )
    db_session.add_all([v1, v2])
    await db_session.flush()
    now = datetime.now(UTC)
    db_session.add_all(
        [
            VendorContact(
                org_id=org.id,
                vendor_id=v1.id,
                kind="phone",
                value="+919000000001",
                registered_at=now,
                registered_via="onboarding",
                status="active",
            ),
            VendorContact(
                org_id=org.id,
                vendor_id=v2.id,
                kind="phone",
                value="+919000000002",
                registered_at=now,
                registered_via="onboarding",
                status="active",
            ),
        ]
    )
    await db_session.flush()

    # Seed an invoice approval to test that invoice approvals are rejected on bank-change apply
    doc = Document(org_id=org.id, doc_type="invoice", created_by=requester.id)
    db_session.add(doc)
    await db_session.flush()
    inv = Invoice(
        org_id=org.id,
        invoice_number_norm="INV-D025-BCR",
        fiscal_year="2026-27",
        status="APPROVED",
        source_document_id=doc.id,
        evidence_epoch=1,
    )
    db_session.add(inv)
    await db_session.flush()
    inv_appr_id = (
        await db_session.execute(
            text(
                "INSERT INTO public.approvals (org_id, invoice_id, subject_type, subject_id, "
                "evidence_epoch, required_role, min_approvals, status, created_by) "
                "VALUES (:o, :inv, 'invoice', :inv, 1, 'approver', 1, 'approved', :u) RETURNING id"
            ),
            {"o": org.id, "inv": inv.id, "u": requester.id},
        )
    ).scalar_one()

    org_id, org_slug, v1_id, v2_id = org.id, org.slug, v1.id, v2.id
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(approvals_router, prefix="/api/v1")
    app.include_router(bank_changes_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        db_session.expire_all()
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    secret_acct = "445566778899"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        req_hdr = await _login_headers(client, org_slug, req_email)
        ctrl_hdr = await _login_headers(client, org_slug, ctrl_email)
        appr_hdr = await _login_headers(client, org_slug, appr_email)

        bcr1 = (
            await client.post(
                "/api/v1/bank-changes",
                json={
                    "vendor_id": str(v1_id),
                    "account_number": secret_acct,
                    "ifsc": "HDFC0005555",
                },
                headers=req_hdr,
            )
        ).json()["id"]
        bcr2 = (
            await client.post(
                "/api/v1/bank-changes",
                json={
                    "vendor_id": str(v2_id),
                    "account_number": "112233445566",
                    "ifsc": "ICIC0005555",
                },
                headers=req_hdr,
            )
        ).json()["id"]

        # Default dev_expose_challenge_code=False omits challenge_code
        monkeypatch.setattr(get_settings(), "dev_expose_challenge_code", False)
        start_hidden = await client.post(
            f"/api/v1/bank-changes/{bcr1}/verify/start",
            json={"channel": "phone_callback", "target_contact": "+919000000001"},
            headers=req_hdr,
        )
        assert start_hidden.status_code == 200
        assert "challenge_code" not in start_hidden.json()

        # Enable dev flag explicitly to obtain code for confirmation test
        monkeypatch.setattr(get_settings(), "dev_expose_challenge_code", True)
        start_vis = await client.post(
            f"/api/v1/bank-changes/{bcr1}/verify/start",
            json={"channel": "phone_callback", "target_contact": "+919000000001"},
            headers=req_hdr,
        )
        assert start_vis.status_code == 200
        vs1 = start_vis.json()["session_id"]
        code1 = start_vis.json()["challenge_code"]

        # Requester cannot confirm own verification (403)
        assert (
            await client.post(
                f"/api/v1/bank-changes/verifications/{vs1}/confirm",
                json={"code": code1},
                headers=req_hdr,
            )
        ).status_code == 403
        # Non-requester confirms
        assert (
            await client.post(
                f"/api/v1/bank-changes/verifications/{vs1}/confirm",
                json={"code": code1},
                headers=ctrl_hdr,
            )
        ).json()["status"] == "verified"

        # Request bank-change approval for bcr1 and bcr2
        a1 = (
            await client.post(f"/api/v1/approvals/bank-changes/{bcr1}/request", headers=req_hdr)
        ).json()["id"]
        a2 = (
            await client.post(f"/api/v1/approvals/bank-changes/{bcr2}/request", headers=req_hdr)
        ).json()["id"]

        # Requester cannot decide own bank-change approval (403)
        assert (
            await client.post(
                f"/api/v1/approvals/bank-changes/{a1}/decide",
                json={"decision": "approve"},
                headers=req_hdr,
            )
        ).status_code == 403
        # Approver-only role fails controller requirement (403)
        assert (
            await client.post(
                f"/api/v1/approvals/bank-changes/{a1}/decide",
                json={"decision": "approve"},
                headers=appr_hdr,
            )
        ).status_code == 403
        # Controller approves a1 and a2
        assert (
            await client.post(
                f"/api/v1/approvals/bank-changes/{a1}/decide",
                json={"decision": "approve"},
                headers=ctrl_hdr,
            )
        ).json()["status"] == "approved"
        assert (
            await client.post(
                f"/api/v1/approvals/bank-changes/{a2}/decide",
                json={"decision": "approve"},
                headers=ctrl_hdr,
            )
        ).json()["status"] == "approved"

        # Invoice approval rejected (403); another BCR's approval rejected (403)
        assert (
            await client.post(
                f"/api/v1/bank-changes/{bcr1}/apply",
                json={"approval_id": str(inv_appr_id)},
                headers=ctrl_hdr,
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/bank-changes/{bcr1}/apply",
                json={"approval_id": a2},
                headers=ctrl_hdr,
            )
        ).status_code == 403

        # Bound approval succeeds & consumes atomically
        assert (
            await client.post(
                f"/api/v1/bank-changes/{bcr1}/apply",
                json={"approval_id": a1},
                headers=ctrl_hdr,
            )
        ).json()["state"] == "APPLIED"

        # Reusing consumed approval rejected (409)
        assert (
            await client.post(
                f"/api/v1/bank-changes/{bcr1}/apply",
                json={"approval_id": a1},
                headers=ctrl_hdr,
            )
        ).status_code == 409

        # Verify no plaintext account number stored in DB or audit_events
        await set_tenant_context(db_session, org_id)
        enc_val = (
            await db_session.execute(
                text(
                    "SELECT requested_account_enc FROM public.bank_change_requests WHERE id = :id"
                ),
                {"id": UUID(bcr1)},
            )
        ).scalar_one()
        assert secret_acct.encode("utf-8") not in bytes(enc_val)
        audits = (
            (
                await db_session.execute(
                    text("SELECT payload::text FROM public.audit_events WHERE subject_id = :id"),
                    {"id": UUID(bcr1)},
                )
            )
            .scalars()
            .all()
        )
        assert all(secret_acct not in a for a in audits)


async def test_d025_payment_hardening_vendor_mismatch_retry_reconcile_and_concurrency() -> None:
    """Real-commit: inactive vendor, payee mismatch, retry guard, reconcile, race."""
    admin_engine = build_engine()
    app_engine = build_engine(get_settings().app_database_url.get_secret_value())
    admin_factory = build_session_factory(admin_engine)
    app_factory = build_session_factory(app_engine)
    passwords = PasswordService(FAST)
    aes_key = resolve_aes_key(None)
    erp = SimulatedErpClient(allow_fault_injection=True)

    try:
        async with admin_factory() as seed:
            org = Organization(name="D025 Pay Org", slug=f"d025-pay-{uuid4().hex[:8]}")
            seed.add(org)
            await seed.flush()
            creator = User(
                org_id=org.id,
                email=f"c-{uuid4().hex[:6]}@synthetic.invalid",
                display_name="C",
                password_hash=passwords.hash_password(SAMPLE),
                status="active",
            )
            approver = User(
                org_id=org.id,
                email=f"a-{uuid4().hex[:6]}@synthetic.invalid",
                display_name="A",
                password_hash=passwords.hash_password(SAMPLE),
                status="active",
            )
            payer = User(
                org_id=org.id,
                email=f"p-{uuid4().hex[:6]}@synthetic.invalid",
                display_name="P",
                password_hash=passwords.hash_password(SAMPLE),
                status="active",
            )
            seed.add_all([creator, approver, payer])
            await seed.flush()

            async def make_invoice_case(
                *, vendor_status: str = "active", inv_ifsc: str = "HDFC0001234"
            ) -> tuple[UUID, UUID, UUID]:
                v = Vendor(
                    org_id=org.id,
                    code=f"VP-{uuid4().hex[:6]}",
                    legal_name="V Pvt",
                    gstin=f"27{uuid4().hex[:8].upper()[:10]}1Z5",
                    state_code="27",
                    status=vendor_status,
                )
                seed.add(v)
                await seed.flush()
                fv = (
                    await seed.execute(
                        text(
                            "INSERT INTO public.fact_versions (org_id, entity_type, entity_id, "
                            "fact_key, version_no, value_json, status) "
                            "VALUES (:o, 'vendor_bank_account', :v, 'bank_account', 1, "
                            "'{\"ifsc\":\"HDFC0001234\"}'::jsonb, 'verified') RETURNING id"
                        ),
                        {"o": org.id, "v": v.id},
                    )
                ).scalar_one()
                await seed.execute(
                    text(
                        "INSERT INTO public.vendor_bank_accounts (org_id, vendor_id, account_enc, "
                        "account_hmac, account_last4, ifsc, valid_during, is_primary, "
                        "fact_version_id, status) "
                        "VALUES (:o, :v, :enc, :hmac, '9012', 'HDFC0001234', "
                        "tstzrange(now() - interval '10 days', NULL), true, :fv, 'active')"
                    ),
                    {
                        "o": org.id,
                        "v": v.id,
                        "enc": encrypt_account_number("123456789012", aes_key),
                        "hmac": b"master-hmac-1234",
                        "fv": fv,
                    },
                )
                doc = Document(org_id=org.id, doc_type="invoice", created_by=creator.id)
                seed.add(doc)
                await seed.flush()
                dv = DocumentVersion(
                    org_id=org.id,
                    document_id=doc.id,
                    version_no=1,
                    storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
                    sha256=uuid4().bytes + uuid4().bytes,
                    size_bytes=64,
                    mime="application/pdf",
                    status="processed",
                    uploaded_by=creator.id,
                )
                seed.add(dv)
                await seed.flush()
                now = datetime.now(UTC)
                er = ExtractionRun(
                    org_id=org.id,
                    document_version_id=dv.id,
                    schema_version="v1",
                    strategy="text_layer",
                    result={},
                    risk_tier="AUTO",
                    status="succeeded",
                    cost_micro_usd=0,
                    started_at=now,
                    finished_at=now,
                )
                seed.add(er)
                await seed.flush()
                inv = Invoice(
                    org_id=org.id,
                    invoice_number_norm=f"INV-{uuid4().hex[:6]}",
                    fiscal_year="2026-27",
                    status="APPROVED",
                    vendor_id=v.id,
                    source_document_id=doc.id,
                    evidence_epoch=1,
                )
                seed.add(inv)
                await seed.flush()
                iv = InvoiceVersion(
                    org_id=org.id,
                    invoice_id=inv.id,
                    version_no=1,
                    taxable_paise=100_000,
                    cgst_paise=0,
                    sgst_paise=0,
                    igst_paise=0,
                    grand_total_paise=100_000,
                    payee_account_hmac=b"master-hmac-1234",
                    payee_ifsc=inv_ifsc,
                    reason="extraction",
                    extraction_run_id=er.id,
                )
                seed.add(iv)
                await seed.flush()
                inv.current_version_id = iv.id
                await seed.flush()
                appr = (
                    await seed.execute(
                        text(
                            "INSERT INTO public.approvals (org_id, invoice_id, subject_type, "
                            "subject_id, evidence_epoch, required_role, min_approvals, status, "
                            "created_by) VALUES (:o, :i, 'invoice', :i, 1, 'approver', 1, "
                            "'approved', :c) RETURNING id"
                        ),
                        {"o": org.id, "i": inv.id, "c": creator.id},
                    )
                ).scalar_one()
                await seed.execute(
                    text(
                        "INSERT INTO public.approval_decisions (org_id, approval_id, invoice_id, "
                        "evidence_epoch, actor_type, actor_user_id, actor_ref, decision) "
                        "VALUES (:o, :a, :i, 1, 'human', :u, :r, 'approved')"
                    ),
                    {
                        "o": org.id,
                        "a": appr,
                        "i": inv.id,
                        "u": approver.id,
                        "r": f"user:{approver.id}",
                    },
                )
                return inv.id, v.id, fv

            inv_inactive, _, _ = await make_invoice_case(vendor_status="on_hold")
            inv_mismatch, _, _ = await make_invoice_case(inv_ifsc="SBIN0009999")
            inv_retry, v_retry, fv_retry = await make_invoice_case()
            inv_conc, _, _ = await make_invoice_case()
            inv_rec, _, _ = await make_invoice_case()
            org_id, payer_id = org.id, payer.id
            await seed.commit()

        # (a) Inactive vendor blocked
        async with app_factory() as s:
            with pytest.raises(DomainError) as exc_v:
                await payments_svc.create_and_submit_payment(
                    s,
                    org_id,
                    inv_inactive,
                    amount_paise=100_000,
                    idempotency_key=f"k-inact-{uuid4().hex[:6]}",
                    actor_user_id=payer_id,
                    actor_ref=f"user:{payer_id}",
                    request_id="r-inact",
                    erp_client=erp,
                )
            assert exc_v.value.details.get("reason") == "vendor_not_active"

        # (c) Payee IFSC mismatch blocked with payee_mismatch
        async with app_factory() as s:
            with pytest.raises(DomainError) as exc_m:
                await payments_svc.create_and_submit_payment(
                    s,
                    org_id,
                    inv_mismatch,
                    amount_paise=100_000,
                    idempotency_key=f"k-mis-{uuid4().hex[:6]}",
                    actor_user_id=payer_id,
                    actor_ref=f"user:{payer_id}",
                    request_id="r-mis",
                    erp_client=erp,
                )
            assert exc_m.value.details.get("reason") == "payee_mismatch"

        # (b) SENT retry re-checks open bank change before ERP
        retry_key = f"k-retry-{uuid4().hex[:6]}"
        erp.queue_fault(retry_key, "timeout")
        async with app_factory() as s:
            with pytest.raises(payments_svc.ErpUnavailableError):
                await payments_svc.create_and_submit_payment(
                    s,
                    org_id,
                    inv_retry,
                    amount_paise=100_000,
                    idempotency_key=retry_key,
                    actor_user_id=payer_id,
                    actor_ref=f"user:{payer_id}",
                    request_id="r-t1",
                    erp_client=erp,
                )
        async with admin_factory() as seed:
            await seed.execute(
                text(
                    "INSERT INTO public.bank_change_requests (org_id, vendor_id, "
                    "requested_account_enc, requested_account_hmac, requested_last4, "
                    "requested_ifsc, claim_fact_version_id, state) "
                    "VALUES (:o, :v, :e, :h, '8888', 'HDFC0001234', :fv, 'SUBMITTED')"
                ),
                {"o": org_id, "v": v_retry, "e": b"e", "h": b"h", "fv": fv_retry},
            )
            await seed.commit()
        async with app_factory() as s:
            with pytest.raises(DomainError) as exc_bcr:
                await payments_svc.create_and_submit_payment(
                    s,
                    org_id,
                    inv_retry,
                    amount_paise=100_000,
                    idempotency_key=retry_key,
                    actor_user_id=payer_id,
                    actor_ref=f"user:{payer_id}",
                    request_id="r-t2",
                    erp_client=erp,
                )
            assert exc_bcr.value.details.get("reason") == "open_bank_change_request"

        # (d) Two concurrent sessions racing on same idempotency_key + row_version bumped
        conc_key = f"k-conc-{uuid4().hex[:6]}"

        async def call_pay(req_id: str) -> payments_svc.PaymentRecord:
            async with app_factory() as s:
                return await payments_svc.create_and_submit_payment(
                    s,
                    org_id,
                    inv_conc,
                    amount_paise=100_000,
                    idempotency_key=conc_key,
                    actor_user_id=payer_id,
                    actor_ref=f"user:{payer_id}",
                    request_id=req_id,
                    erp_client=erp,
                )

        r_a, r_b = await asyncio.gather(call_pay("r-c1"), call_pay("r-c2"))
        assert r_a.id == r_b.id
        async with app_factory() as s:
            await set_tenant_context(s, org_id)
            rv = (
                await s.execute(
                    text("SELECT row_version FROM public.invoices WHERE id = :id"),
                    {"id": inv_conc},
                )
            ).scalar_one()
            assert rv >= 2

        async with app_factory() as s:
            with pytest.raises(VersionConflictError):
                await payments_svc.create_and_submit_payment(
                    s,
                    org_id,
                    inv_conc,
                    amount_paise=100_001,
                    idempotency_key=conc_key,
                    actor_user_id=payer_id,
                    actor_ref=f"user:{payer_id}",
                    request_id="r-c3",
                    erp_client=erp,
                )

        # (e) Reconcile without stored erp_reference fails closed (never trusts readback's own ref)
        rec_key = f"k-rec-{uuid4().hex[:6]}"
        erp.queue_fault(rec_key, "timeout")
        async with app_factory() as s:
            with pytest.raises(payments_svc.ErpUnavailableError):
                await payments_svc.create_and_submit_payment(
                    s,
                    org_id,
                    inv_rec,
                    amount_paise=100_000,
                    idempotency_key=rec_key,
                    actor_user_id=payer_id,
                    actor_ref=f"user:{payer_id}",
                    request_id="r-rec1",
                    erp_client=erp,
                )
        # Seed ERP with a CONFIRMED record while DB has erp_reference=NULL
        erp._by_idempotency[(org_id, rec_key)] = ErpReadback(
            erp_reference="SIMERP-UNSTORED",
            status="CONFIRMED",
            amount_paise=100_000,
            currency="INR",
            payee_account_hmac=b"master-hmac-1234",
        )
        async with app_factory() as s:
            summary = await payments_svc.reconcile_stale_payments(
                s, org_id, erp_client=erp, timeout_seconds=0, request_id="r-rec2"
            )
            assert summary.failed >= 1
    finally:
        await app_engine.dispose()
        await admin_engine.dispose()
