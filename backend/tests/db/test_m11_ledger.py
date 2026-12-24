"""Real-Postgres DB & HTTP tests for M11 evidence packs, RLS, RBAC, and triggers."""

from collections.abc import AsyncIterator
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
from app.api.v1.auth import router as auth_router
from app.api.v1.ledger import router as ledger_router
from app.config import Settings
from app.db.audit import append_audit_event
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import Organization, Permission, Role, RolePermission, User, UserRole
from app.db.models.transactions import Invoice, InvoiceVersion
from app.db.models.vendors import Vendor
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-m11-pass"


async def _login_headers(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"org_slug": slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    csrf = resp.json()["csrf_token"]
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


async def test_m11_seal_verify_rbac_rls_and_append_only_trigger(
    db_session: AsyncSession,
) -> None:
    """Seals an invoice pack, verifies hash, enforces RBAC/RLS, and blocks mutations."""
    passwords = PasswordService(FAST)
    org = Organization(name="M11 Org", slug=f"m11-{uuid4().hex[:8]}")
    other = Organization(name="M11 Other", slug=f"m11-other-{uuid4().hex[:8]}")
    db_session.add_all([org, other])
    await db_session.flush()

    exp_email = f"m11-exp-{uuid4().hex[:6]}@synthetic.invalid"
    read_email = f"m11-read-{uuid4().hex[:6]}@synthetic.invalid"
    other_email = f"m11-other-{uuid4().hex[:6]}@synthetic.invalid"
    exporter = User(
        org_id=org.id,
        email=exp_email,
        display_name="Exporter",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    reader = User(
        org_id=org.id,
        email=read_email,
        display_name="Reader",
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
    db_session.add_all([exporter, reader, other_user])
    await db_session.flush()

    exp_role = f"m11_exp_{uuid4().hex[:8]}"
    read_role = f"m11_read_{uuid4().hex[:8]}"
    db_session.add_all(
        [Role(key=exp_role, description="exp"), Role(key=read_role, description="rd")]
    )
    await db_session.flush()
    for pkey in ("ledger.read", "ledger.export"):
        if await db_session.get(Permission, pkey) is None:
            db_session.add(Permission(key=pkey, description=pkey))
            await db_session.flush()
        db_session.add(RolePermission(role_key=exp_role, permission_key=pkey))
    db_session.add(RolePermission(role_key=read_role, permission_key="ledger.read"))
    db_session.add_all(
        [
            UserRole(org_id=org.id, user_id=exporter.id, role_key=exp_role),
            UserRole(org_id=org.id, user_id=reader.id, role_key=read_role),
            UserRole(org_id=other.id, user_id=other_user.id, role_key=exp_role),
        ]
    )
    await db_session.flush()

    vendor = Vendor(
        org_id=org.id,
        code=f"VM11-{uuid4().hex[:6]}",
        legal_name="M11 Vendor Pvt Ltd",
        gstin=f"27{uuid4().hex[:8].upper()[:10]}1Z5",
        state_code="27",
        status="active",
    )
    db_session.add(vendor)
    await db_session.flush()

    doc = Document(org_id=org.id, doc_type="invoice", created_by=exporter.id)
    db_session.add(doc)
    await db_session.flush()
    dv = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=128,
        mime="application/pdf",
        status="processed",
        uploaded_by=exporter.id,
    )
    db_session.add(dv)
    await db_session.flush()
    now = datetime.now(UTC)
    run = ExtractionRun(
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
    db_session.add(run)
    await db_session.flush()

    inv = Invoice(
        org_id=org.id,
        invoice_number_norm=f"INV-M11-{uuid4().hex[:6]}",
        fiscal_year="2026-27",
        status="PAID_VERIFIED",
        vendor_id=vendor.id,
        source_document_id=doc.id,
        evidence_epoch=1,
    )
    db_session.add(inv)
    await db_session.flush()
    iv = InvoiceVersion(
        org_id=org.id,
        invoice_id=inv.id,
        version_no=1,
        taxable_paise=250_000,
        cgst_paise=0,
        sgst_paise=0,
        igst_paise=0,
        grand_total_paise=250_000,
        payee_ifsc="HDFC0001234",
        reason="extraction",
        extraction_run_id=run.id,
    )
    db_session.add(iv)
    await db_session.flush()
    inv.current_version_id = iv.id
    await db_session.flush()

    await set_tenant_context(db_session, org.id)
    await append_audit_event(
        db_session,
        org_id=org.id,
        event_type="invoice.paid_verified",
        actor_ref=f"user:{exporter.id}",
        subject_type="invoice",
        subject_id=inv.id,
        payload={"invoice_id": str(inv.id), "amount_paise": 250_000},
        request_id="req-m11-seed",
        created_at=now,
    )

    org_id = org.id
    org_slug = org.slug
    other_slug = other.slug
    invoice_id = inv.id
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(ledger_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        db_session.expire_all()
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        exp_hdr = await _login_headers(client, org_slug, exp_email)
        read_hdr = await _login_headers(client, org_slug, read_email)
        other_hdr = await _login_headers(client, other_slug, other_email)

        # Reader without ledger.export is blocked (403)
        denied = await client.post(f"/api/v1/ledger/invoices/{invoice_id}/seal", headers=read_hdr)
        assert denied.status_code == 403

        # Exporter seals evidence pack (200)
        sealed = await client.post(f"/api/v1/ledger/invoices/{invoice_id}/seal", headers=exp_hdr)
        assert sealed.status_code == 200
        pack_id = sealed.json()["id"]
        sha_hex = sealed.json()["pack_sha256_hex"]
        assert len(sha_hex) == 64
        assert sealed.json()["audit_chain_valid"] is True

        # Reader can list, inspect detail, and verify hash
        listed = await client.get(f"/api/v1/ledger/packs?invoice_id={invoice_id}", headers=read_hdr)
        assert listed.status_code == 200
        assert len(listed.json()) == 1

        detail = await client.get(f"/api/v1/ledger/packs/{pack_id}", headers=read_hdr)
        assert detail.status_code == 200
        pj = detail.json()["pack_json"]
        assert pj["invoice"]["version"]["grand_total_paise"] == 250_000
        assert len(pj["audit_events"]) == 1

        verified = await client.post(f"/api/v1/ledger/packs/{pack_id}/verify", headers=read_hdr)
        assert verified.status_code == 200
        assert verified.json()["valid"] is True
        assert verified.json()["computed_sha256_hex"] == sha_hex

        # Cross-tenant RLS blocks listing and fetching org A's pack
        assert (await client.get("/api/v1/ledger/packs", headers=other_hdr)).json() == []
        assert (
            await client.get(f"/api/v1/ledger/packs/{pack_id}", headers=other_hdr)
        ).status_code == 404

    # Append-only immutability trigger blocks UPDATE even as table owner
    await db_session.execute(text("RESET ROLE"))
    await set_tenant_context(db_session, org_id)
    with pytest.raises(DBAPIError):
        await db_session.execute(
            text("UPDATE public.evidence_packs SET pack_version = 'v2' WHERE id = :id"),
            {"id": UUID(pack_id)},
        )
