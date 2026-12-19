"""Invoice routes: list and detail (with extraction evidence)."""

from datetime import date
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.api.deps import DbSession, require_permission
from app.db.repositories import invoices as invoices_repo
from app.domain.auth import Principal
from app.domain.errors import NotFoundError

router = APIRouter(prefix="/invoices", tags=["invoices"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("invoice.read"))]


class InvoiceSummary(BaseModel):
    """One invoice in a list."""

    id: UUID
    status: str
    invoice_number_norm: str
    fiscal_year: str
    vendor_id: UUID | None
    source_document_id: UUID


class LineOut(BaseModel):
    """An invoice line (amounts in paise)."""

    line_no: int
    description: str
    hsn_sac: str | None
    qty: str
    unit_price_paise: int
    taxable_paise: int
    tax_rate_bp: int


class VersionOut(BaseModel):
    """Current invoice values. The payee account number is never returned."""

    version_no: int
    invoice_date: date | None
    due_date: date | None
    currency: str
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    grand_total_paise: int
    payee_ifsc: str | None
    has_payee_account: bool


class InvoiceOut(InvoiceSummary):
    """An invoice with its extraction evidence."""

    po_id: UUID | None
    risk_tier: str | None
    risk_reasons: list[str]
    extraction_status: str | None
    extraction_error: str | None
    cost_micro_usd: int | None
    issues: list[dict[str, Any]]
    fields: list[dict[str, Any]]
    version: VersionOut | None
    lines: list[LineOut]


@router.get("", response_model=list[InvoiceSummary])
async def list_invoices(
    _principal: ReadPrincipal,
    session: DbSession,
    document_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[InvoiceSummary]:
    """List recent invoices, optionally for one document."""
    rows = await invoices_repo.list_invoices(session, document_id=document_id, limit=limit)
    out = [
        InvoiceSummary(
            id=i.id,
            status=i.status,
            invoice_number_norm=i.invoice_number_norm,
            fiscal_year=i.fiscal_year,
            vendor_id=i.vendor_id,
            source_document_id=i.source_document_id,
        )
        for i in rows
    ]
    await session.commit()
    return out


@router.get("/{invoice_id}", response_model=InvoiceOut)
async def read_invoice(
    invoice_id: UUID,
    _principal: ReadPrincipal,
    session: DbSession,
) -> InvoiceOut:
    """Return an invoice, its current values, lines, risk tier, issues and field evidence."""
    invoice = await invoices_repo.get_invoice(session, invoice_id)
    if invoice is None:
        raise NotFoundError("Invoice not found.")
    version = await invoices_repo.get_current_version(session, invoice)
    lines = await invoices_repo.get_lines(session, version.id) if version is not None else []
    run = await invoices_repo.latest_run_for_document(session, invoice.source_document_id)
    result: dict[str, Any] = run.result if run is not None else {}
    risk: dict[str, Any] = result.get("risk", {})
    out = InvoiceOut(
        id=invoice.id,
        status=invoice.status,
        invoice_number_norm=invoice.invoice_number_norm,
        fiscal_year=invoice.fiscal_year,
        vendor_id=invoice.vendor_id,
        source_document_id=invoice.source_document_id,
        po_id=invoice.po_id,
        risk_tier=run.risk_tier if run is not None else None,
        risk_reasons=list(risk.get("reasons", [])),
        extraction_status=run.status if run is not None else None,
        extraction_error=result.get("error"),
        cost_micro_usd=run.cost_micro_usd if run is not None else None,
        issues=list(result.get("issues", [])),
        fields=list(result.get("fields", [])),
        version=(
            VersionOut(
                version_no=version.version_no,
                invoice_date=version.invoice_date,
                due_date=version.due_date,
                currency=version.currency,
                taxable_paise=version.taxable_paise,
                cgst_paise=version.cgst_paise,
                sgst_paise=version.sgst_paise,
                igst_paise=version.igst_paise,
                grand_total_paise=version.grand_total_paise,
                payee_ifsc=version.payee_ifsc,
                has_payee_account=version.payee_account_hmac is not None,
            )
            if version is not None
            else None
        ),
        lines=[
            LineOut(
                line_no=line.line_no,
                description=line.description,
                hsn_sac=line.hsn_sac,
                qty=str(line.qty),
                unit_price_paise=line.unit_price_paise,
                taxable_paise=line.taxable_paise,
                tax_rate_bp=line.tax_rate_bp,
            )
            for line in lines
        ],
    )
    await session.commit()
    return out
