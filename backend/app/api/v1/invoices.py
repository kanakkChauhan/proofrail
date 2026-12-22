"""Invoice routes: list and detail (with extraction evidence)."""

from datetime import date
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.db.repositories import invoices as invoices_repo
from app.domain.auth import Principal
from app.domain.errors import NotFoundError, VersionConflictError
from app.services import guard_run, match_run
from app.services import policies as policies_svc

router = APIRouter(prefix="/invoices", tags=["invoices"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("invoice.read"))]
GuardPrincipal = Annotated[Principal, Depends(require_permission("invoice.guard"))]
MatchPrincipal = Annotated[Principal, Depends(require_permission("invoice.match"))]
PolicyEvalPrincipal = Annotated[Principal, Depends(require_permission("policy.evaluate"))]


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


class GuardOut(BaseModel):
    """Result of running the deterministic guard on an invoice."""

    invoice_id: UUID
    verdict: str
    reasons: list[str]
    from_status: str
    to_status: str
    audited: bool


@router.post(
    "/{invoice_id}/guard",
    response_model=GuardOut,
    dependencies=[Depends(require_csrf)],
)
async def run_invoice_guard(
    invoice_id: UUID,
    principal: GuardPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> GuardOut:
    """Re-run the deterministic guard on an invoice under tenant RLS."""
    try:
        outcome = await guard_run.guard_invoice(
            session,
            principal.org_id,
            invoice_id,
            actor_ref=f"user:{principal.user_id}",
            request_id=request_id,
        )
    except guard_run.GuardConflictError as exc:
        raise VersionConflictError("Invoice changed during guard evaluation.") from exc
    if outcome is None:
        raise NotFoundError("Invoice not found.")
    await session.commit()
    return GuardOut(
        invoice_id=invoice_id,
        verdict=outcome.decision.verdict.value,
        reasons=list(outcome.decision.reasons),
        from_status=outcome.from_status,
        to_status=outcome.to_status or outcome.from_status,
        audited=outcome.audited,
    )


class MatchOut(BaseModel):
    """Result of running gated three-way matching on an invoice."""

    invoice_id: UUID
    from_status: str
    to_status: str
    issue_codes: list[str]
    mapped_lines: dict[str, int]
    audited: bool


@router.post(
    "/{invoice_id}/match",
    response_model=MatchOut,
    dependencies=[Depends(require_csrf)],
)
async def run_invoice_match(
    invoice_id: UUID,
    principal: MatchPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> MatchOut:
    """Run 3-way matching gated on an ADVANCE invoice.guarded event."""
    outcome = await match_run.match_invoice(
        session,
        principal.org_id,
        invoice_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    if outcome is None:
        raise NotFoundError("Invoice not found.")
    await session.commit()
    return MatchOut(
        invoice_id=invoice_id,
        from_status=outcome.from_status,
        to_status=outcome.to_status,
        issue_codes=list(outcome.decision.issue_codes),
        mapped_lines={str(k): v for k, v in outcome.mapped_lines.items()},
        audited=outcome.audited,
    )


class PolicyCheckOut(BaseModel):
    """Result of evaluating active approval policies for an invoice."""

    invoice_id: UUID
    evidence_epoch: int
    grand_total_paise: int
    required_role: str
    min_approvals: int
    citation_ref: str | None
    citations: list[str]
    claim_ids: list[UUID]
    audited: bool


@router.post(
    "/{invoice_id}/policy-check",
    response_model=PolicyCheckOut,
    dependencies=[Depends(require_csrf)],
)
async def run_invoice_policy_check(
    invoice_id: UUID,
    principal: PolicyEvalPrincipal,
    session: DbSession,
    request_id: RequestId,
    q: str | None = None,
) -> PolicyCheckOut:
    """Retrieve active policies, resolve limits, and store policy citations as claims."""
    outcome = await policies_svc.evaluate_invoice_policy(
        session,
        principal.org_id,
        invoice_id,
        query=q,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    if outcome is None:
        raise NotFoundError("Invoice not found.")
    await session.commit()
    return PolicyCheckOut(
        invoice_id=outcome.invoice_id,
        evidence_epoch=outcome.evidence_epoch,
        grand_total_paise=outcome.grand_total_paise,
        required_role=outcome.requirement.required_role,
        min_approvals=outcome.requirement.min_approvals,
        citation_ref=outcome.requirement.citation_ref,
        citations=[c.citation_ref for c in outcome.citations],
        claim_ids=list(outcome.claim_ids),
        audited=outcome.audited,
    )


class ClaimOut(BaseModel):
    """One claim row joined with its backing evidence anchor."""

    claim_id: UUID
    evidence_id: UUID
    field: str
    line_no: int | None
    value_raw: str
    anchor_status: str
    status: str
    evidence_epoch: int
    page_no: int | None
    box: list[float] | None
    policy_chunk_id: UUID | None
    raw_text: str


class InvoiceClaimsOut(BaseModel):
    """Claims and evidence anchors for one invoice."""

    invoice_id: UUID
    evidence_epoch: int
    claims: list[ClaimOut]


_LIST_CLAIMS_SQL = text(
    """
    SELECT c.id AS claim_id,
           c.evidence_id,
           c.field,
           c.line_no,
           c.value_raw,
           c.anchor_status,
           c.status,
           c.evidence_epoch,
           e.page_no,
           e.box,
           e.policy_chunk_id,
           e.raw_text
    FROM public.claims AS c
    JOIN public.evidence AS e ON e.id = c.evidence_id
    WHERE c.invoice_id = :invoice_id
    ORDER BY c.evidence_epoch DESC, c.created_at DESC, c.field ASC
    """
)


@router.get("/{invoice_id}/claims", response_model=InvoiceClaimsOut)
async def list_invoice_claims(
    invoice_id: UUID,
    _principal: ReadPrincipal,
    session: DbSession,
) -> InvoiceClaimsOut:
    """Return claims and evidence anchors for an invoice under tenant RLS."""
    invoice = await invoices_repo.get_invoice(session, invoice_id)
    if invoice is None:
        raise NotFoundError("Invoice not found.")
    rows = (await session.execute(_LIST_CLAIMS_SQL, {"invoice_id": invoice_id})).all()
    out = InvoiceClaimsOut(
        invoice_id=invoice.id,
        evidence_epoch=int(invoice.evidence_epoch),
        claims=[
            ClaimOut(
                claim_id=r.claim_id,
                evidence_id=r.evidence_id,
                field=str(r.field),
                line_no=r.line_no,
                value_raw=str(r.value_raw),
                anchor_status=str(r.anchor_status),
                status=str(r.status),
                evidence_epoch=int(r.evidence_epoch),
                page_no=r.page_no,
                box=[float(v) for v in r.box] if isinstance(r.box, list) else None,
                policy_chunk_id=r.policy_chunk_id,
                raw_text=str(r.raw_text),
            )
            for r in rows
        ],
    )
    await session.commit()
    return out
