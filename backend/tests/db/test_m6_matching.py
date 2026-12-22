"""Real-Postgres DB & HTTP tests for gated three-way matching under proofrail_app."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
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
from app.db.audit import append_audit_event, verify_audit_chain
from app.db.models.audit import AuditEvent
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.db.models.transactions import (
    GoodsReceipt,
    GRNLine,
    Invoice,
    InvoiceLine,
    InvoiceVersion,
    POLine,
    PurchaseOrder,
)
from app.db.models.vendors import Vendor
from app.db.session import set_tenant_context
from app.domain.errors import DomainError, IllegalTransitionError
from app.security.passwords import PasswordService
from app.services import match_run
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-match-pass"
CSRF_HEADER = "X-CSRF-Token"


@dataclass
class MatchFixture:
    org_id: UUID
    user_id: UUID
    invoice_id: UUID
    po_id: UUID
    po_line_id: UUID
    slug: str
    email: str


async def _seed_match_scenario(
    db: AsyncSession,
    *,
    risk_tier: str = "AUTO",
    inv_price_paise: int = 100_000,
    grn_qty: Decimal | None = Decimal("10.000"),
    link_po: bool = True,
    with_advance_guard: bool = True,
    epoch: int = 1,
) -> MatchFixture:
    passwords = PasswordService(FAST)
    org = Organization(name="Match Org", slug=f"match-{uuid4().hex[:8]}")
    db.add(org)
    await db.flush()

    email = f"matcher-{uuid4().hex[:6]}@synthetic.invalid"
    user = User(
        org_id=org.id,
        email=email,
        display_name="Match User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    vendor = Vendor(org_id=org.id, code="V-MATCH", legal_name="Match Vendor", status="active")
    db.add_all([user, vendor])
    await db.flush()

    role_key = f"match_role_{uuid4().hex[:8]}"
    perm_name = "invoice.match"
    db.add(Role(key=role_key, description="synthetic match role"))
    if await db.get(Permission, perm_name) is None:
        db.add(Permission(key=perm_name, description="synthetic match permission"))
    await db.flush()
    db.add(RolePermission(role_key=role_key, permission_key=perm_name))
    db.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
    await db.flush()

    po = PurchaseOrder(
        org_id=org.id,
        vendor_id=vendor.id,
        po_number=f"PO-{uuid4().hex[:6]}",
        currency="INR",
        total_paise=1_000_000,
        ordered_on=date(2026, 12, 1),
        status="open",
    )
    db.add(po)
    await db.flush()

    po_line = POLine(
        org_id=org.id,
        po_id=po.id,
        line_no=1,
        item_code="W-1",
        description="Widget",
        qty=Decimal("10.000"),
        unit_price_paise=100_000,
        tax_rate_bp=1800,
    )
    db.add(po_line)
    await db.flush()

    if grn_qty is not None:
        grn = GoodsReceipt(
            org_id=org.id,
            po_id=po.id,
            grn_number=f"GRN-{uuid4().hex[:6]}",
            received_on=date(2026, 12, 20),
        )
        db.add(grn)
        await db.flush()
        db.add(
            GRNLine(
                org_id=org.id,
                grn_id=grn.id,
                po_line_id=po_line.id,
                qty_received=grn_qty,
            )
        )
        await db.flush()

    doc = Document(org_id=org.id, doc_type="invoice", vendor_id=vendor.id, created_by=user.id)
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

    now = datetime(2026, 12, 20, tzinfo=UTC)
    run = ExtractionRun(
        org_id=org.id,
        document_version_id=doc_ver.id,
        schema_version="v1",
        strategy="text_layer",
        result={"fields": []},
        risk_tier=risk_tier,
        status="succeeded",
        cost_micro_usd=0,
        started_at=now,
        finished_at=now,
    )
    db.add(run)
    await db.flush()

    inv = Invoice(
        org_id=org.id,
        vendor_id=vendor.id,
        po_id=po.id if link_po else None,
        invoice_number_norm=f"INV-{uuid4().hex[:6]}",
        fiscal_year="2026-27",
        status="VALIDATING",
        source_document_id=doc.id,
        evidence_epoch=epoch,
    )
    db.add(inv)
    await db.flush()

    inv_ver = InvoiceVersion(
        org_id=org.id,
        invoice_id=inv.id,
        version_no=1,
        taxable_paise=inv_price_paise * 10,
        cgst_paise=inv_price_paise * 9 // 10,
        sgst_paise=inv_price_paise * 9 // 10,
        igst_paise=0,
        grand_total_paise=inv_price_paise * 10 + (inv_price_paise * 18 // 10),
        reason="extraction",
        extraction_run_id=run.id,
    )
    db.add(inv_ver)
    await db.flush()

    inv.current_version_id = inv_ver.id
    db.add(
        InvoiceLine(
            org_id=org.id,
            invoice_version_id=inv_ver.id,
            line_no=1,
            description="Widget",
            qty=Decimal("10.000"),
            unit_price_paise=inv_price_paise,
            taxable_paise=inv_price_paise * 10,
            tax_rate_bp=1800,
            mapping_status="none",
        )
    )
    await db.flush()

    if with_advance_guard:
        await append_audit_event(
            db,
            org_id=org.id,
            event_type="invoice.guarded",
            actor_ref="system:guard",
            subject_type="invoice",
            subject_id=inv.id,
            payload={
                "invoice_id": str(inv.id),
                "verdict": "ADVANCE",
                "reasons": [],
                "reasons_key": "",
                "from": "VALIDATING",
                "to": "VALIDATING",
                "epoch": str(epoch),
            },
            request_id=f"guard:{inv.id}",
        )

    return MatchFixture(
        org_id=org.id,
        user_id=user.id,
        invoice_id=inv.id,
        po_id=po.id,
        po_line_id=po_line.id,
        slug=org.slug,
        email=email,
    )


async def test_match_fails_closed_without_advance_guard_event(db_session: AsyncSession) -> None:
    """Matching raises IllegalTransitionError if no ADVANCE guard event exists for epoch."""
    fx = await _seed_match_scenario(db_session, with_advance_guard=False)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, fx.org_id)

    with pytest.raises(IllegalTransitionError):
        await match_run.match_invoice(db_session, fx.org_id, fx.invoice_id)


async def test_match_fails_closed_after_evidence_epoch_bump(db_session: AsyncSession) -> None:
    """An ADVANCE guard event from an older evidence_epoch does not authorize matching."""
    fx = await _seed_match_scenario(db_session, with_advance_guard=True, epoch=1)
    await db_session.execute(
        text("UPDATE invoices SET evidence_epoch = 2 WHERE id = :id"),
        {"id": fx.invoice_id},
    )
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, fx.org_id)

    with pytest.raises(IllegalTransitionError):
        await match_run.match_invoice(db_session, fx.org_id, fx.invoice_id)


async def test_match_moves_to_ready_for_payment_and_audits(db_session: AsyncSession) -> None:
    """Exact 3-way match with ADVANCE guard + AUTO risk moves to READY_FOR_PAYMENT."""
    fx = await _seed_match_scenario(db_session, risk_tier="AUTO")
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, fx.org_id)

    outcome = await match_run.match_invoice(db_session, fx.org_id, fx.invoice_id)
    assert outcome is not None
    assert outcome.from_status == "VALIDATING"
    assert outcome.to_status == "READY_FOR_PAYMENT"
    assert outcome.decision.issue_codes == ()
    assert outcome.mapped_lines == {1: 1}
    assert outcome.audited is True

    inv = await db_session.get(Invoice, fx.invoice_id)
    assert inv is not None
    assert inv.status == "READY_FOR_PAYMENT"
    assert (await verify_audit_chain(db_session, fx.org_id)).valid


async def test_match_price_mismatch_moves_to_exception(db_session: AsyncSession) -> None:
    """Price discrepancy moves VALIDATING -> EXCEPTION and audits issue_codes."""
    fx = await _seed_match_scenario(db_session, inv_price_paise=105_000)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, fx.org_id)

    outcome = await match_run.match_invoice(db_session, fx.org_id, fx.invoice_id)
    assert outcome is not None
    assert outcome.to_status == "EXCEPTION"
    assert outcome.decision.issue_codes == ("price_mismatch",)

    events = (
        (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.org_id == fx.org_id,
                    AuditEvent.event_type == "invoice.matched",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].payload["issue_codes"] == ["price_mismatch"]


async def test_match_http_route_enforces_csrf_and_returns_ready(
    db_session: AsyncSession,
) -> None:
    """POST /api/v1/invoices/{id}/match enforces CSRF and moves guarded invoice to READY."""
    fx = await _seed_match_scenario(db_session, risk_tier="AUTO")
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(invoices_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"org_slug": fx.slug, "email": fx.email, "password": SAMPLE},
        )
        assert login.status_code == 200
        cookie = {"Cookie": login.headers.get_list("set-cookie")[0].split(";", 1)[0]}
        csrf = str(login.json()["csrf_token"])

        no_csrf = await client.post(f"/api/v1/invoices/{fx.invoice_id}/match", headers=cookie)
        assert no_csrf.status_code == 403

        ok = await client.post(
            f"/api/v1/invoices/{fx.invoice_id}/match",
            headers={**cookie, CSRF_HEADER: csrf, "X-Request-ID": "req-match-http-1"},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["to_status"] == "READY_FOR_PAYMENT"
        assert body["issue_codes"] == []
        assert body["audited"] is True
