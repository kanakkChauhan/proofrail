"""Real-Postgres DB & HTTP tests for M10 part 2 bank-change activation & guards."""

from collections.abc import AsyncIterator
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
from app.api.v1.bank_changes import router as bank_changes_router
from app.config import Settings, get_settings
from app.db.models.identity import Organization, Permission, Role, RolePermission, User, UserRole
from app.db.models.vendors import Vendor, VendorContact
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-m10p2-pass"


async def _login_headers(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"org_slug": slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    csrf = resp.json()["csrf_token"]
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


async def test_m10_part2_preregistered_contact_retries_activation_and_reject(
    db_session: AsyncSession,
) -> None:
    """Blocks unregistered contacts, tracks retries, activates new primary bank, and rejects."""
    passwords = PasswordService(FAST)
    org = Organization(name="M10P2 Org", slug=f"m10p2-{uuid4().hex[:8]}")
    db_session.add(org)
    await db_session.flush()

    req_email = f"m10-req-{uuid4().hex[:6]}@synthetic.invalid"
    app_email = f"m10-app-{uuid4().hex[:6]}@synthetic.invalid"
    requester = User(
        org_id=org.id,
        email=req_email,
        display_name="Maker",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    applier = User(
        org_id=org.id,
        email=app_email,
        display_name="Checker",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db_session.add_all([requester, applier])
    await db_session.flush()

    role_key = f"m10p2_role_{uuid4().hex[:8]}"
    db_session.add(Role(key=role_key, description="m10p2"))
    await db_session.flush()
    for perm_key in (
        "bank_change.read",
        "bank_change.create",
        "bank_change.verify",
        "bank_change.apply",
        "bank_change.reject",
    ):
        if await db_session.get(Permission, perm_key) is None:
            db_session.add(Permission(key=perm_key, description=perm_key))
            await db_session.flush()
        db_session.add(RolePermission(role_key=role_key, permission_key=perm_key))
    db_session.add_all(
        [
            UserRole(org_id=org.id, user_id=requester.id, role_key=role_key),
            UserRole(org_id=org.id, user_id=applier.id, role_key=role_key),
        ]
    )
    await db_session.flush()

    vendor = Vendor(
        org_id=org.id,
        code=f"V10-{uuid4().hex[:6]}",
        legal_name="M10P2 Vendor Pvt Ltd",
        gstin=f"27{uuid4().hex[:8].upper()[:10]}1Z5",
        state_code="27",
        status="active",
    )
    db_session.add(vendor)
    await db_session.flush()

    now = datetime.now(UTC)
    db_session.add_all(
        [
            VendorContact(
                org_id=org.id,
                vendor_id=vendor.id,
                kind="phone",
                value="+919900112233",
                registered_at=now,
                registered_via="onboarding",
                status="active",
            ),
            VendorContact(
                org_id=org.id,
                vendor_id=vendor.id,
                kind="phone",
                value="+919900000000",
                registered_at=now,
                registered_via="onboarding",
                status="frozen",
            ),
        ]
    )
    await db_session.flush()

    # Seed an existing active primary bank account to verify supersession on APPLY
    old_fv = (
        await db_session.execute(
            text(
                "INSERT INTO public.fact_versions "
                "(org_id, entity_type, entity_id, fact_key, version_no, value_json, status) "
                "VALUES (:o, 'vendor_bank_account', :v, 'bank_account', 1, "
                '\'{"ifsc":"SBIN0000001","last4":"1111"}\'::jsonb, \'verified\') RETURNING id'
            ),
            {"o": org.id, "v": vendor.id},
        )
    ).scalar_one()
    old_acc = (
        await db_session.execute(
            text(
                "INSERT INTO public.vendor_bank_accounts "
                "(org_id, vendor_id, account_enc, account_hmac, account_last4, ifsc, "
                "valid_during, is_primary, fact_version_id, status) "
                "VALUES (:o, :v, :e, :h, '1111', 'SBIN0000001', "
                "tstzrange(now() - interval '30 days', NULL), true, :fv, 'active') RETURNING id"
            ),
            {"o": org.id, "v": vendor.id, "e": b"old-e", "h": b"old-h", "fv": old_fv},
        )
    ).scalar_one()

    org_id = org.id
    org_slug = org.slug
    vendor_id = vendor.id
    requester_id = requester.id

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(bank_changes_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        db_session.expire_all()
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    settings = get_settings()
    prev_expose = settings.dev_expose_challenge_code
    settings.dev_expose_challenge_code = True
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            req_hdr = await _login_headers(client, org_slug, req_email)
            app_hdr = await _login_headers(client, org_slug, app_email)

            create_r = await client.post(
                "/api/v1/bank-changes",
                json={
                    "vendor_id": str(vendor_id),
                    "account_number": "998877665544",
                    "ifsc": "ICIC0004321",
                },
                headers=req_hdr,
            )
            assert create_r.status_code == 200
            bcr_id = create_r.json()["id"]

            # Unregistered & frozen contacts blocked (409)
            for bad_phone in ("+911111111111", "+919900000000"):
                bad_r = await client.post(
                    f"/api/v1/bank-changes/{bcr_id}/verify/start",
                    json={"channel": "phone_callback", "target_contact": bad_phone},
                    headers=req_hdr,
                )
                assert bad_r.status_code == 409

            # Active pre-registered contact succeeds
            start_r = await client.post(
                f"/api/v1/bank-changes/{bcr_id}/verify/start",
                json={"channel": "phone_callback", "target_contact": "+919900112233"},
                headers=req_hdr,
            )
            assert start_r.status_code == 200
            vs_id = start_r.json()["session_id"]
            code = start_r.json()["challenge_code"]

            # Wrong code once stays pending (retryable), correct code verifies
            wrong_r = await client.post(
                f"/api/v1/bank-changes/verifications/{vs_id}/confirm",
                json={"code": "WRONG"},
                headers=app_hdr,
            )
            assert wrong_r.status_code == 200
            assert wrong_r.json()["status"] == "pending"

            ok_r = await client.post(
                f"/api/v1/bank-changes/verifications/{vs_id}/confirm",
                json={"code": code},
                headers=app_hdr,
            )
            assert ok_r.status_code == 200
            assert ok_r.json()["status"] == "verified"

            # Seed bound BCR approval and apply -> supersedes old bank, activates new
            await set_tenant_context(db_session, org_id)
            appr_id = (
                await db_session.execute(
                    text(
                        "INSERT INTO public.approvals (org_id, invoice_id, subject_type, "
                        "subject_id, evidence_epoch, required_role, min_approvals, "
                        "status, created_by) "
                        "VALUES (:o, NULL, 'bank_change_request', :bcr, 1, 'controller', "
                        "1, 'approved', :u) RETURNING id"
                    ),
                    {"o": org_id, "bcr": UUID(bcr_id), "u": requester_id},
                )
            ).scalar_one()

            apply_r = await client.post(
                f"/api/v1/bank-changes/{bcr_id}/apply",
                json={"approval_id": str(appr_id)},
                headers=app_hdr,
            )
            assert apply_r.status_code == 200
            assert apply_r.json()["state"] == "APPLIED"

            await set_tenant_context(db_session, org_id)
            old_row = (
                await db_session.execute(
                    text(
                        "SELECT status, is_primary FROM public.vendor_bank_accounts WHERE id = :id"
                    ),
                    {"id": old_acc},
                )
            ).first()
            assert old_row is not None
            assert old_row.status == "superseded"
            assert old_row.is_primary is False

            new_row = (
                await db_session.execute(
                    text(
                        "SELECT b.account_last4, b.ifsc, b.status, fv.status AS fv_status "
                        "FROM public.vendor_bank_accounts b "
                        "JOIN public.fact_versions fv ON fv.id = b.fact_version_id "
                        "WHERE b.vendor_id = :v AND b.is_primary = true"
                    ),
                    {"v": vendor_id},
                )
            ).first()
            assert new_row is not None
            assert new_row.account_last4.strip() == "5544"
            assert new_row.ifsc.strip() == "ICIC0004321"
            assert new_row.status == "active"
            assert new_row.fv_status == "verified"

            # Second request can be rejected -> REJECTED
            create2 = await client.post(
                "/api/v1/bank-changes",
                json={
                    "vendor_id": str(vendor_id),
                    "account_number": "111122223333",
                    "ifsc": "HDFC0009999",
                },
                headers=req_hdr,
            )
            assert create2.status_code == 200
            bcr2_id = create2.json()["id"]
            rej_r = await client.post(
                f"/api/v1/bank-changes/{bcr2_id}/reject",
                json={"target_state": "REJECTED", "reason": "suspect email"},
                headers=app_hdr,
            )
            assert rej_r.status_code == 200
            assert rej_r.json()["state"] == "REJECTED"
    finally:
        settings.dev_expose_challenge_code = prev_expose
