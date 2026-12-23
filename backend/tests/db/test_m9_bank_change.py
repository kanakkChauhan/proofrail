"""Real-Postgres DB & HTTP tests for M9 bank-change verification and cross-tenant RLS."""

from collections.abc import AsyncIterator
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
from app.api.v1.bank_changes import router as bank_changes_router
from app.config import Settings
from app.db.models.identity import Organization, Permission, Role, RolePermission, User, UserRole
from app.db.models.vendors import Vendor, VendorContact
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services import bank_change as bcr_svc
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-m9-pass"


@dataclass
class M9Env:
    org_id: UUID
    other_org_id: UUID
    requester_id: UUID
    applier_id: UUID
    slug: str
    requester_email: str
    applier_email: str
    other_slug: str
    other_email: str
    vendor_id: UUID


async def _seed_m9_env(db: AsyncSession) -> M9Env:
    passwords = PasswordService(FAST)
    org = Organization(name="M9 Org", slug=f"m9-{uuid4().hex[:8]}")
    other = Organization(name="M9 Other", slug=f"m9-other-{uuid4().hex[:8]}")
    db.add_all([org, other])
    await db.flush()

    req_email = f"req-{uuid4().hex[:6]}@synthetic.invalid"
    app_email = f"app-{uuid4().hex[:6]}@synthetic.invalid"
    other_email = f"other-{uuid4().hex[:6]}@synthetic.invalid"

    requester = User(
        org_id=org.id,
        email=req_email,
        display_name="Requester",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    applier = User(
        org_id=org.id,
        email=app_email,
        display_name="Applier",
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
    db.add_all([requester, applier, other_user])
    await db.flush()

    role_key = f"m9_role_{uuid4().hex[:8]}"
    db.add(Role(key=role_key, description="synthetic m9 role"))
    await db.flush()
    for perm_key in (
        "bank_change.read",
        "bank_change.create",
        "bank_change.verify",
        "bank_change.apply",
        "bank_change.reject",
    ):
        if await db.get(Permission, perm_key) is None:
            db.add(Permission(key=perm_key, description=perm_key))
            await db.flush()
        db.add(RolePermission(role_key=role_key, permission_key=perm_key))
    for uid, oid in (
        (requester.id, org.id),
        (applier.id, org.id),
        (other_user.id, other.id),
    ):
        db.add(UserRole(org_id=oid, user_id=uid, role_key=role_key))
    await db.flush()

    vendor = Vendor(
        org_id=org.id,
        code=f"V-{uuid4().hex[:6]}",
        legal_name="M9 Vendor Pvt Ltd",
        gstin=f"27{uuid4().hex[:8].upper()[:10]}1Z5",
        state_code="27",
        status="active",
    )
    db.add(vendor)
    await db.flush()
    db.add(
        VendorContact(
            org_id=org.id,
            vendor_id=vendor.id,
            kind="phone",
            value="+919876543210",
            registered_at=datetime.now(UTC),
            registered_via="onboarding",
            status="active",
        )
    )
    await db.flush()

    return M9Env(
        org_id=org.id,
        other_org_id=other.id,
        requester_id=requester.id,
        applier_id=applier.id,
        slug=org.slug,
        requester_email=req_email,
        applier_email=app_email,
        other_slug=other.slug,
        other_email=other_email,
        vendor_id=vendor.id,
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


async def test_bank_change_verification_sod_and_rls(db_session: AsyncSession) -> None:
    """Verifies M9 session flow, maker-checker SoD, cross-tenant RLS, and FK wiring."""
    env = await _seed_m9_env(db_session)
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

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        req_hdr = await _login_headers(client, env.slug, env.requester_email)
        app_hdr = await _login_headers(client, env.slug, env.applier_email)
        other_hdr = await _login_headers(client, env.other_slug, env.other_email)

        create_resp = await client.post(
            "/api/v1/bank-changes",
            json={
                "vendor_id": str(env.vendor_id),
                "account_number": "123456789012",
                "ifsc": "HDFC0001234",
            },
            headers=req_hdr,
        )
        assert create_resp.status_code == 200
        bcr_id = create_resp.json()["id"]

        # Cross-tenant isolation
        other_list = await client.get("/api/v1/bank-changes", headers=other_hdr)
        assert other_list.status_code == 200
        assert other_list.json() == []

        # Start verification session
        start_resp = await client.post(
            f"/api/v1/bank-changes/{bcr_id}/verify/start",
            json={"channel": "phone_callback", "target_contact": "+919876543210"},
            headers=req_hdr,
        )
        assert start_resp.status_code == 200
        vs_id = start_resp.json()["session_id"]
        code = start_resp.json()["challenge_code"]

        # Confirm verification session
        confirm_resp = await client.post(
            f"/api/v1/bank-changes/verifications/{vs_id}/confirm",
            json={"code": code},
            headers=app_hdr,
        )
        assert confirm_resp.status_code == 200
        assert confirm_resp.json()["status"] == "verified"

        # Seed a real approved M8 approval row and verify maker-checker SoD + apply
        await set_tenant_context(db_session, env.org_id)
        doc_id = (
            await db_session.execute(
                text(
                    "INSERT INTO public.documents (org_id, doc_type, created_by) "
                    "VALUES (:org, 'invoice', :uid) RETURNING id"
                ),
                {"org": env.org_id, "uid": env.requester_id},
            )
        ).scalar_one()
        inv_id = (
            await db_session.execute(
                text(
                    "INSERT INTO public.invoices (org_id, invoice_number_norm, fiscal_year, "
                    "status, source_document_id, evidence_epoch) "
                    "VALUES (:org, 'INV-M9-1', '2026-27', 'VALIDATING', :doc, 1) RETURNING id"
                ),
                {"org": env.org_id, "doc": doc_id},
            )
        ).scalar_one()
        appr_id = (
            await db_session.execute(
                text(
                    "INSERT INTO public.approvals (org_id, invoice_id, evidence_epoch, "
                    "required_role, min_approvals, status, created_by) "
                    "VALUES (:org, :inv, 1, 'approver', 1, 'approved', :uid) RETURNING id"
                ),
                {"org": env.org_id, "inv": inv_id, "uid": env.requester_id},
            )
        ).scalar_one()

        # Requester cannot apply own bank change (403)
        self_apply = await client.post(
            f"/api/v1/bank-changes/{bcr_id}/apply",
            json={"approval_id": str(appr_id)},
            headers=req_hdr,
        )
        assert self_apply.status_code == 403

        # Second user applies with linked approval_id -> APPLIED
        ok_apply = await client.post(
            f"/api/v1/bank-changes/{bcr_id}/apply",
            json={"approval_id": str(appr_id)},
            headers=app_hdr,
        )
        assert ok_apply.status_code == 200
        assert ok_apply.json()["state"] == "APPLIED"
        assert ok_apply.json()["verification_session_id"] == vs_id
        assert ok_apply.json()["approval_id"] == str(appr_id)

        # Direct service sanity check on listed record
        recs = await bcr_svc.list_bank_change_requests(db_session, vendor_id=env.vendor_id)
        assert len(recs) == 1
        assert UUID(bcr_id) == recs[0].id
