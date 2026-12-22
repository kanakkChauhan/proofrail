"""PostgreSQL constraint tests for M1 Part B (documents, emails, transactions)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BankChangeRequest,
    Document,
    DocumentVersion,
    Email,
    ExtractionRun,
    FactVersion,
    Invoice,
    InvoiceLine,
    InvoiceVersion,
    Organization,
    PurchaseOrder,
    User,
    Vendor,
)


async def _setup_org_user_vendor(
    session: AsyncSession,
    prefix: str,
) -> tuple[Organization, User, Vendor]:
    org = Organization(name="Synthetic Corp", slug=f"{prefix}-{uuid4().hex[:8]}")
    session.add(org)
    await session.flush()

    user = User(
        org_id=org.id,
        email=f"clerk-{uuid4().hex[:6]}@synthetic.in",
        display_name="AP Clerk",
        password_hash="fake_argon2id_hash_placeholder",
        status="active",
    )
    vendor = Vendor(
        org_id=org.id,
        code=f"V-{uuid4().hex[:6]}",
        legal_name="Synthetic Supplier Pvt Ltd",
        status="active",
    )
    session.add_all([user, vendor])
    await session.flush()
    return org, user, vendor


async def test_document_and_first_version_deferred_fk_in_one_transaction(
    db_session: AsyncSession,
) -> None:
    """Document + DocumentVersion insert cleanly in one transaction via deferred FK."""
    org, user, vendor = await _setup_org_user_vendor(db_session, "doc-defer")

    doc_id = uuid4()
    version_id = uuid4()

    # Insert Document pointing at version_id BEFORE DocumentVersion exists
    db_session.add(
        Document(
            id=doc_id,
            org_id=org.id,
            doc_type="invoice",
            title="Synthetic Invoice 001",
            vendor_id=vendor.id,
            current_version_id=version_id,
            created_by=user.id,
        )
    )
    await db_session.flush()

    db_session.add(
        DocumentVersion(
            id=version_id,
            org_id=org.id,
            document_id=doc_id,
            version_no=1,
            storage_key=f"raw/{doc_id}/v1.pdf",
            sha256=uuid4().bytes + uuid4().bytes,
            size_bytes=1024,
            mime="application/pdf",
            status="received",
            uploaded_by=user.id,
        )
    )
    await db_session.flush()

    # Force immediate validation of all deferred constraints (simulates COMMIT check)
    await db_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))

    # A dangling current_version_id must still fail when deferred constraints are checked
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                Document(
                    org_id=org.id,
                    doc_type="invoice",
                    current_version_id=uuid4(),
                    created_by=user.id,
                )
            )
            await db_session.flush()
            await db_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


async def test_bank_change_request_source_email_fk_rejects_unknown_email(
    db_session: AsyncSession,
) -> None:
    """bank_change_requests.source_email_id enforces FK to emails(id)."""
    org, user, vendor = await _setup_org_user_vendor(db_session, "bcr-email")
    fv = FactVersion(
        org_id=org.id,
        entity_type="vendor_bank_account",
        entity_id=vendor.id,
        fact_key="bank_change_claim",
        version_no=1,
        value_json={"source": "test"},
        status="proposed",
    )
    db_session.add(fv)
    await db_session.flush()

    # Unknown email id must be rejected
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                BankChangeRequest(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    requested_account_enc=b"fake_enc",
                    requested_account_hmac=b"fake_hmac",
                    requested_last4="1234",
                    requested_ifsc="TEST0000001",
                    source_email_id=uuid4(),
                    claim_fact_version_id=fv.id,
                    state="SUBMITTED",
                )
            )
            await db_session.flush()

    # Valid email id succeeds
    doc = Document(org_id=org.id, doc_type="email", created_by=user.id)
    db_session.add(doc)
    await db_session.flush()

    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"raw/{doc.id}/v1.eml",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=512,
        mime="message/rfc822",
        status="received",
        uploaded_by=user.id,
    )
    db_session.add(doc_ver)
    await db_session.flush()

    email = Email(
        org_id=org.id,
        message_id=f"<{uuid4().hex}@synthetic.in>",
        document_version_id=doc_ver.id,
        from_addr="billing@synthetic-supplier.in",
        to_addrs=["ap@synthetic.in"],
        subject="Bank details update request",
        headers={"from": "billing@synthetic-supplier.in"},
        body_text="Synthetic body text",
        vendor_id=vendor.id,
        direction="inbound",
    )
    db_session.add(email)
    await db_session.flush()

    db_session.add(
        BankChangeRequest(
            org_id=org.id,
            vendor_id=vendor.id,
            requested_account_enc=b"fake_enc",
            requested_account_hmac=b"fake_hmac",
            requested_last4="1234",
            requested_ifsc="TEST0000001",
            source_email_id=email.id,
            claim_fact_version_id=fv.id,
            state="SUBMITTED",
        )
    )
    await db_session.flush()


async def test_extraction_runs_and_currency_checks(db_session: AsyncSession) -> None:
    """extraction_runs enforces terminal status CHECK and purchase_orders checks currency."""
    org, user, vendor = await _setup_org_user_vendor(db_session, "ext-po")

    doc = Document(org_id=org.id, doc_type="invoice", created_by=user.id)
    db_session.add(doc)
    await db_session.flush()

    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"raw/{doc.id}/v1.pdf",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=2048,
        mime="application/pdf",
        status="processed",
        uploaded_by=user.id,
    )
    db_session.add(doc_ver)
    await db_session.flush()

    now = datetime(2026, 12, 13, tzinfo=UTC)

    # Valid terminal status succeeds
    db_session.add(
        ExtractionRun(
            org_id=org.id,
            document_version_id=doc_ver.id,
            schema_version="v1",
            strategy="text_layer",
            result={"fields": {}},
            risk_tier="AUTO",
            status="succeeded",
            cost_micro_usd=0,
            started_at=now,
            finished_at=now,
        )
    )
    await db_session.flush()

    # Non-terminal status rejected per D-005
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                ExtractionRun(
                    org_id=org.id,
                    document_version_id=doc_ver.id,
                    schema_version="v1",
                    strategy="text_layer",
                    result={},
                    risk_tier="AUTO",
                    status="running",
                    cost_micro_usd=0,
                    started_at=now,
                )
            )
            await db_session.flush()

    # Default INR currency succeeds on PurchaseOrder
    po = PurchaseOrder(
        org_id=org.id,
        po_number="PO-2026-0001",
        vendor_id=vendor.id,
        status="open",
        total_paise=500_000,
        ordered_on=date(2026, 12, 1),
    )
    db_session.add(po)
    await db_session.flush()
    assert po.currency == "INR"

    # Non-3-char currency rejected by CHECK
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                PurchaseOrder(
                    org_id=org.id,
                    po_number="PO-2026-0002",
                    vendor_id=vendor.id,
                    status="open",
                    currency="RUPEE",
                    total_paise=500_000,
                    ordered_on=date(2026, 12, 1),
                )
            )
            await db_session.flush()


async def test_invoices_partial_unique_deferred_fk_and_versions(
    db_session: AsyncSession,
) -> None:
    """invoices enforces partial unique (excluding CANCELLED), 19-state CHECK, and deferred FK."""
    org, user, vendor = await _setup_org_user_vendor(db_session, "inv")

    doc = Document(org_id=org.id, doc_type="invoice", vendor_id=vendor.id, created_by=user.id)
    db_session.add(doc)
    await db_session.flush()

    inv_id = uuid4()
    inv_ver_id = uuid4()

    # Insert Invoice pointing at inv_ver_id BEFORE InvoiceVersion exists
    db_session.add(
        Invoice(
            id=inv_id,
            org_id=org.id,
            vendor_id=vendor.id,
            invoice_number_norm="INV-2026-100",
            fiscal_year="2026-27",
            status="RECEIVED",
            current_version_id=inv_ver_id,
            source_document_id=doc.id,
        )
    )
    await db_session.flush()

    # Automated extraction: created_by is NULL per D-005
    db_session.add(
        InvoiceVersion(
            id=inv_ver_id,
            org_id=org.id,
            invoice_id=inv_id,
            version_no=1,
            taxable_paise=100_000,
            cgst_paise=9_000,
            sgst_paise=9_000,
            igst_paise=0,
            grand_total_paise=118_000,
            reason="extraction",
            created_by=None,
        )
    )
    await db_session.flush()
    await db_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))

    db_session.add(
        InvoiceLine(
            org_id=org.id,
            invoice_version_id=inv_ver_id,
            line_no=1,
            description="Synthetic service line",
            qty=Decimal("2.500"),
            unit_price_paise=40_000,
            taxable_paise=100_000,
            tax_rate_bp=1800,
            mapping_status="none",
        )
    )
    await db_session.flush()

    # Duplicate non-CANCELLED invoice for same vendor/number/FY rejected
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                Invoice(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    invoice_number_norm="INV-2026-100",
                    fiscal_year="2026-27",
                    status="VALIDATING",
                    source_document_id=doc.id,
                )
            )
            await db_session.flush()

    # CANCELLED invoice with same vendor/number/FY is allowed
    db_session.add(
        Invoice(
            org_id=org.id,
            vendor_id=vendor.id,
            invoice_number_norm="INV-2026-100",
            fiscal_year="2026-27",
            status="CANCELLED",
            source_document_id=doc.id,
        )
    )
    await db_session.flush()

    # Invalid invoice status rejected by 19-state CHECK
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                Invoice(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    invoice_number_norm="INV-2026-101",
                    fiscal_year="2026-27",
                    status="UNKNOWN_STATE",
                    source_document_id=doc.id,
                )
            )
            await db_session.flush()

    # Invalid invoice_versions.reason rejected per D-005
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                InvoiceVersion(
                    org_id=org.id,
                    invoice_id=inv_id,
                    version_no=2,
                    taxable_paise=100_000,
                    cgst_paise=9_000,
                    sgst_paise=9_000,
                    igst_paise=0,
                    grand_total_paise=118_000,
                    reason="manual_override",
                )
            )
            await db_session.flush()
