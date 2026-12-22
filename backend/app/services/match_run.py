"""Gated three-way matching service for invoices (M6 closure, D-017).

Invariants:
- Runs only when the invoice is in VALIDATING and has an 'invoice.guarded' audit
  event with verdict='ADVANCE' for the invoice's current evidence_epoch.
- Uses app.domain.matching (propose_mapping, three_way_issues, decide_match_status).
- Moves status with optimistic row_version CAS and writes 'invoice.matched' audit
  event in the same transaction (idempotent on re-run).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event
from app.db.models.transactions import GRNLine, InvoiceLine, POLine
from app.domain.errors import IllegalTransitionError, VersionConflictError
from app.domain.invoice import LineData
from app.domain.matching import (
    MatchDecision,
    PoLineRef,
    decide_match_status,
    propose_mapping,
    three_way_issues,
)
from app.domain.money import Money

EVENT_TYPE = "invoice.matched"
_GUARD_EVENT_TYPE = "invoice.guarded"
_MATCHABLE_STATUSES = frozenset({"VALIDATING"})


@dataclass(frozen=True)
class MatchOutcome:
    """Result of running gated three-way matching on one invoice."""

    decision: MatchDecision
    from_status: str
    to_status: str
    mapped_lines: dict[int, int]
    audited: bool


_LOAD_INVOICE = text(
    """
    SELECT i.status AS status,
           i.po_id AS po_id,
           i.current_version_id AS version_id,
           i.row_version AS row_version,
           i.evidence_epoch AS epoch,
           (SELECT r.risk_tier FROM extraction_runs r
              JOIN document_versions v ON v.id = r.document_version_id
             WHERE v.document_id = i.source_document_id AND r.status = 'succeeded'
             ORDER BY r.created_at DESC LIMIT 1) AS risk_tier
    FROM invoices i
    WHERE i.id = :id
    FOR UPDATE OF i
    """
)

_HAS_ADVANCE_GUARD = text(
    """
    SELECT count(*) FROM audit_events
    WHERE org_id = :org
      AND event_type = :et
      AND payload->>'invoice_id' = :inv
      AND payload->>'epoch' = :epoch
      AND payload->>'verdict' = 'ADVANCE'
    """
)

_SEEN_MATCH = text(
    """
    SELECT count(*) FROM audit_events
    WHERE org_id = :org
      AND event_type = :et
      AND payload->>'invoice_id' = :inv
      AND payload->>'epoch' = :epoch
      AND payload->>'to' = :to_status
      AND payload->>'issues_key' = :ikey
    """
)

_MOVE = text(
    "UPDATE invoices SET status = :to, row_version = row_version + 1 "
    "WHERE id = :id AND row_version = :rv RETURNING id"
)


async def match_invoice(
    session: AsyncSession,
    org_id: UUID,
    invoice_id: UUID,
    *,
    actor_ref: str = "system:match",
    request_id: str | None = None,
) -> MatchOutcome | None:
    """Run 3-way matching gated on an ADVANCE invoice.guarded event for the current epoch.

    The caller owns the transaction and sets tenant context.
    """
    row = (await session.execute(_LOAD_INVOICE, {"id": invoice_id})).first()
    if row is None:
        return None

    if row.status not in _MATCHABLE_STATUSES:
        raise IllegalTransitionError(
            "Invoice status is not eligible for matching.",
            details={"status": row.status},
        )

    advance_count = (
        await session.execute(
            _HAS_ADVANCE_GUARD,
            {
                "org": org_id,
                "et": _GUARD_EVENT_TYPE,
                "inv": str(invoice_id),
                "epoch": str(row.epoch),
            },
        )
    ).scalar_one()
    if not advance_count:
        raise IllegalTransitionError(
            "Matching requires an ADVANCE invoice.guarded event for the current epoch.",
            details={"epoch": int(row.epoch)},
        )

    inv_lines_db: list[InvoiceLine] = []
    if row.version_id is not None:
        inv_lines_db = list(
            (
                await session.execute(
                    select(InvoiceLine)
                    .where(InvoiceLine.invoice_version_id == row.version_id)
                    .order_by(InvoiceLine.line_no.asc())
                )
            )
            .scalars()
            .all()
        )

    inv_lines = [
        LineData(
            line_no=line.line_no,
            description=line.description,
            hsn_sac=line.hsn_sac,
            qty=line.qty,
            unit_price=Decimal(line.unit_price_paise) / Decimal(100),
            taxable=Money(line.taxable_paise),
            tax_rate_bp=line.tax_rate_bp,
        )
        for line in inv_lines_db
    ]

    po_refs: list[PoLineRef] = []
    received_by_po_line_no: dict[int, Decimal] = {}
    if row.po_id is not None:
        po_rows = (
            (
                await session.execute(
                    select(POLine).where(POLine.po_id == row.po_id).order_by(POLine.line_no.asc())
                )
            )
            .scalars()
            .all()
        )
        po_id_to_no = {p.id: p.line_no for p in po_rows}
        po_refs = [
            PoLineRef(
                line_no=p.line_no,
                item_code=p.item_code,
                description=p.description,
                qty=p.qty,
                unit_price_paise=p.unit_price_paise,
                tax_rate_bp=p.tax_rate_bp,
            )
            for p in po_rows
        ]
        if po_id_to_no:
            grn_rows = (
                (
                    await session.execute(
                        select(GRNLine).where(GRNLine.po_line_id.in_(list(po_id_to_no.keys())))
                    )
                )
                .scalars()
                .all()
            )
            for grn in grn_rows:
                po_no = po_id_to_no[grn.po_line_id]
                received_by_po_line_no[po_no] = (
                    received_by_po_line_no.get(po_no, Decimal(0)) + grn.qty_received
                )

    mapping = propose_mapping(inv_lines, po_refs) if (row.po_id is not None and po_refs) else {}
    issues = (
        three_way_issues(inv_lines, po_refs, received_by_po_line_no, mapping)
        if row.po_id is not None
        else []
    )
    decision = decide_match_status(
        issues,
        has_po=row.po_id is not None,
        has_lines=bool(inv_lines),
        risk_tier=row.risk_tier or "",
    )

    to_status = decision.status
    issues_key = ",".join(decision.issue_codes)
    seen = (
        await session.execute(
            _SEEN_MATCH,
            {
                "org": org_id,
                "et": EVENT_TYPE,
                "inv": str(invoice_id),
                "epoch": str(row.epoch),
                "to_status": to_status,
                "ikey": issues_key,
            },
        )
    ).scalar_one()

    if to_status != row.status:
        moved = await session.execute(
            _MOVE, {"to": to_status, "id": invoice_id, "rv": row.row_version}
        )
        if moved.first() is None:
            raise VersionConflictError("Invoice changed during three-way matching.")

    if seen:
        return MatchOutcome(decision, row.status, to_status, mapping, False)

    payload: dict[str, Any] = {
        "invoice_id": str(invoice_id),
        "po_id": str(row.po_id) if row.po_id is not None else None,
        "from": row.status,
        "to": to_status,
        "epoch": str(row.epoch),
        "issue_codes": list(decision.issue_codes),
        "issues_key": issues_key,
        "mapped_lines": {str(k): v for k, v in mapping.items()},
    }
    await append_audit_event(
        session,
        org_id=org_id,
        event_type=EVENT_TYPE,
        actor_ref=actor_ref,
        subject_type="invoice",
        subject_id=invoice_id,
        payload=payload,
        request_id=request_id if request_id is not None else f"match:{invoice_id}",
        created_at=datetime.now(UTC),
    )
    return MatchOutcome(decision, row.status, to_status, mapping, True)
