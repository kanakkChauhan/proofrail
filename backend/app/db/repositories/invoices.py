"""Persistence queries for invoices and extraction runs (repositories never commit)."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.documents import Document, ExtractionRun
from app.db.models.transactions import Invoice, InvoiceLine, InvoiceVersion, PurchaseOrder
from app.db.models.vendors import Vendor


@dataclass(frozen=True)
class NewLine:
    """An invoice line ready to be stored (amounts in paise)."""

    line_no: int
    description: str
    hsn_sac: str | None
    qty: Decimal
    unit_price_paise: int
    taxable_paise: int
    tax_rate_bp: int


@dataclass(frozen=True)
class VersionValues:
    """Invoice header values for a new invoice version."""

    invoice_date: date | None
    due_date: date | None
    currency: str
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    grand_total_paise: int
    payee_account_hmac: bytes | None
    payee_ifsc: str | None


async def find_vendor_by_gstin(session: AsyncSession, org_id: UUID, gstin: str) -> Vendor | None:
    """Find the vendor with this GSTIN in the current tenant."""
    stmt = (
        select(Vendor)
        .where(Vendor.org_id == org_id, Vendor.gstin == gstin)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def find_po_by_number(
    session: AsyncSession,
    org_id: UUID,
    po_number: str,
) -> PurchaseOrder | None:
    """Find a purchase order by number in the current tenant."""
    stmt = select(PurchaseOrder).where(
        PurchaseOrder.org_id == org_id,
        PurchaseOrder.po_number == po_number,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_invoice_by_document(session: AsyncSession, document_id: UUID) -> Invoice | None:
    """Find the invoice created from a document, if any."""
    stmt = select(Invoice).where(Invoice.source_document_id == document_id)
    return (await session.execute(stmt)).scalars().first()


async def find_active_invoice(
    session: AsyncSession,
    *,
    org_id: UUID,
    vendor_id: UUID | None,
    number_norm: str,
    fiscal_year: str,
) -> Invoice | None:
    """Find a non-cancelled invoice with the same vendor, normalised number and fiscal year."""
    stmt = select(Invoice).where(
        Invoice.org_id == org_id,
        Invoice.vendor_id.is_not_distinct_from(vendor_id),
        Invoice.invoice_number_norm == number_norm,
        Invoice.fiscal_year == fiscal_year,
        Invoice.status != "CANCELLED",
    )
    return (await session.execute(stmt)).scalars().first()


async def find_same_amount_invoice(
    session: AsyncSession,
    *,
    org_id: UUID,
    vendor_id: UUID,
    grand_total_paise: int,
    invoice_date: date,
) -> Invoice | None:
    """Find another invoice from the vendor with the same total and date."""
    stmt = (
        select(Invoice)
        .join(InvoiceVersion, Invoice.current_version_id == InvoiceVersion.id)
        .where(
            Invoice.org_id == org_id,
            Invoice.vendor_id == vendor_id,
            Invoice.status != "CANCELLED",
            InvoiceVersion.grand_total_paise == grand_total_paise,
            InvoiceVersion.invoice_date == invoice_date,
        )
        .limit(1)
    )
    return (await session.execute(stmt)).scalars().first()


async def monthly_spend_micro_usd(session: AsyncSession, since: datetime) -> int:
    """Total model cost recorded in the current tenant since `since`."""
    stmt = select(func.coalesce(func.sum(ExtractionRun.cost_micro_usd), 0)).where(
        ExtractionRun.created_at >= since
    )
    return int((await session.execute(stmt)).scalar_one())


async def create_invoice(
    session: AsyncSession,
    *,
    org_id: UUID,
    vendor_id: UUID | None,
    po_id: UUID | None,
    number_norm: str,
    fiscal_year: str,
    status: str,
    source_document_id: UUID,
) -> Invoice:
    """Insert an invoice header."""
    invoice = Invoice(
        org_id=org_id,
        vendor_id=vendor_id,
        po_id=po_id,
        invoice_number_norm=number_norm,
        fiscal_year=fiscal_year,
        status=status,
        source_document_id=source_document_id,
    )
    session.add(invoice)
    await session.flush()
    return invoice


async def insert_extraction_run(
    session: AsyncSession,
    *,
    org_id: UUID,
    document_version_id: UUID,
    schema_version: str,
    strategy: str,
    result: dict[str, Any],
    risk_tier: str,
    status: str,
    cost_micro_usd: int,
    started_at: datetime,
    finished_at: datetime,
) -> ExtractionRun:
    """Insert an append-only extraction run."""
    run = ExtractionRun(
        org_id=org_id,
        document_version_id=document_version_id,
        schema_version=schema_version,
        strategy=strategy,
        result=result,
        risk_tier=risk_tier,
        status=status,
        cost_micro_usd=cost_micro_usd,
        started_at=started_at,
        finished_at=finished_at,
    )
    session.add(run)
    await session.flush()
    return run


async def insert_version(
    session: AsyncSession,
    *,
    invoice: Invoice,
    run_id: UUID,
    values: VersionValues,
    lines: list[NewLine],
) -> InvoiceVersion:
    """Insert version 1 of an invoice with its lines and make it the current version."""
    version = InvoiceVersion(
        org_id=invoice.org_id,
        invoice_id=invoice.id,
        version_no=1,
        invoice_date=values.invoice_date,
        due_date=values.due_date,
        currency=values.currency,
        taxable_paise=values.taxable_paise,
        cgst_paise=values.cgst_paise,
        sgst_paise=values.sgst_paise,
        igst_paise=values.igst_paise,
        grand_total_paise=values.grand_total_paise,
        payee_account_hmac=values.payee_account_hmac,
        payee_ifsc=values.payee_ifsc,
        reason="extraction",
        extraction_run_id=run_id,
    )
    session.add(version)
    await session.flush()
    session.add_all(
        InvoiceLine(
            org_id=invoice.org_id,
            invoice_version_id=version.id,
            line_no=line.line_no,
            description=line.description,
            hsn_sac=line.hsn_sac,
            qty=line.qty,
            unit_price_paise=line.unit_price_paise,
            taxable_paise=line.taxable_paise,
            tax_rate_bp=line.tax_rate_bp,
            mapping_status="none",
        )
        for line in lines
    )
    invoice.current_version_id = version.id
    await session.flush()
    return version


async def get_invoice(session: AsyncSession, invoice_id: UUID) -> Invoice | None:
    """Load an invoice in the current tenant."""
    stmt = select(Invoice).where(Invoice.id == invoice_id).execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_invoices(
    session: AsyncSession,
    *,
    document_id: UUID | None,
    limit: int,
) -> list[Invoice]:
    """List recent invoices, optionally for one source document."""
    stmt = select(Invoice).order_by(Invoice.created_at.desc()).limit(limit)
    if document_id is not None:
        stmt = stmt.where(Invoice.source_document_id == document_id)
    return list((await session.execute(stmt)).scalars().all())


async def get_current_version(session: AsyncSession, invoice: Invoice) -> InvoiceVersion | None:
    """Load an invoice's current version."""
    if invoice.current_version_id is None:
        return None
    stmt = select(InvoiceVersion).where(InvoiceVersion.id == invoice.current_version_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_lines(session: AsyncSession, version_id: UUID) -> list[InvoiceLine]:
    """Load a version's lines in order."""
    stmt = (
        select(InvoiceLine)
        .where(InvoiceLine.invoice_version_id == version_id)
        .order_by(InvoiceLine.line_no)
    )
    return list((await session.execute(stmt)).scalars().all())


async def latest_run_for_document(
    session: AsyncSession,
    document_id: UUID,
) -> ExtractionRun | None:
    """Load the newest extraction run for a document's current version."""
    stmt = (
        select(ExtractionRun)
        .join(Document, Document.current_version_id == ExtractionRun.document_version_id)
        .where(Document.id == document_id)
        .order_by(ExtractionRun.created_at.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalars().first()
