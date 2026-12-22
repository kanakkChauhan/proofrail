"""Tenant-scoped read-only SQL tools for the M7 invoice investigator agent."""

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.policy.retrieval import retrieve_policy_chunks

_INVOICE_SUMMARY_SQL = text(
    """
    SELECT i.id,
           i.invoice_number_norm,
           i.fiscal_year,
           i.status,
           i.vendor_id,
           i.po_id,
           i.evidence_epoch,
           v.currency,
           v.taxable_paise,
           v.cgst_paise,
           v.sgst_paise,
           v.igst_paise,
           v.grand_total_paise,
           v.invoice_date,
           v.due_date
    FROM public.invoices AS i
    LEFT JOIN public.invoice_versions AS v
      ON v.id = i.current_version_id
    WHERE i.id = :inv_id
    """
)

_PO_HEADER_SQL = text(
    """
    SELECT po.id, po.po_number, po.status, po.currency, po.total_paise, po.ordered_on
    FROM public.purchase_orders AS po
    JOIN public.invoices AS i ON i.po_id = po.id
    WHERE i.id = :inv_id
    """
)

_PO_LINES_SQL = text(
    """
    SELECT pl.id, pl.line_no, pl.item_code, pl.description, pl.qty, pl.unit_price_paise,
           pl.tax_rate_bp
    FROM public.po_lines AS pl
    WHERE pl.po_id = :po_id
    ORDER BY pl.line_no ASC
    """
)

_GRN_LIST_SQL = text(
    """
    SELECT g.id, g.grn_number, g.received_on
    FROM public.goods_receipts AS g
    WHERE g.po_id = :po_id
    ORDER BY g.received_on ASC, g.grn_number ASC
    """
)

_GRN_TOTALS_SQL = text(
    """
    SELECT gl.po_line_id, COALESCE(SUM(gl.qty_received), 0) AS qty_received
    FROM public.grn_lines AS gl
    JOIN public.goods_receipts AS g ON g.id = gl.grn_id
    WHERE g.po_id = :po_id
    GROUP BY gl.po_line_id
    """
)

_CLAIMS_EVIDENCE_SQL = text(
    """
    SELECT c.id AS claim_id,
           c.field,
           c.line_no,
           c.value_raw,
           c.anchor_status,
           c.status,
           c.evidence_epoch,
           e.page_no,
           e.policy_chunk_id,
           e.raw_text
    FROM public.claims AS c
    JOIN public.evidence AS e ON e.id = c.evidence_id
    WHERE c.invoice_id = :inv_id
    ORDER BY c.created_at DESC, c.field ASC
    LIMIT 50
    """
)

_MATCH_LINES_SQL = text(
    """
    SELECT il.line_no,
           il.description,
           il.qty AS inv_qty,
           il.unit_price_paise AS inv_price_paise,
           il.po_line_id,
           pl.qty AS po_qty,
           pl.unit_price_paise AS po_price_paise
    FROM public.invoices AS i
    JOIN public.invoice_lines AS il ON il.invoice_version_id = i.current_version_id
    LEFT JOIN public.po_lines AS pl ON pl.id = il.po_line_id
    WHERE i.id = :inv_id
    ORDER BY il.line_no ASC
    """
)

_AUDIT_HISTORY_SQL = text(
    """
    SELECT event_type, payload, created_at
    FROM public.audit_events
    WHERE subject_type = 'invoice' AND subject_id = :inv_id
    ORDER BY created_at DESC
    LIMIT 10
    """
)


async def execute_read_tool_query(
    session: AsyncSession,
    *,
    invoice_id: UUID,
    tool_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Execute one allowlisted read-only tool scoped strictly to invoice_id under RLS."""
    if tool_name == "get_invoice_summary":
        row = (await session.execute(_INVOICE_SUMMARY_SQL, {"inv_id": invoice_id})).first()
        if row is None:
            return {"found": False}
        return {
            "found": True,
            "invoice_id": str(row.id),
            "invoice_number_norm": row.invoice_number_norm,
            "fiscal_year": row.fiscal_year,
            "status": row.status,
            "vendor_id": str(row.vendor_id) if row.vendor_id else None,
            "po_id": str(row.po_id) if row.po_id else None,
            "evidence_epoch": int(row.evidence_epoch),
            "currency": row.currency,
            "taxable_paise": int(row.taxable_paise) if row.taxable_paise is not None else None,
            "cgst_paise": int(row.cgst_paise) if row.cgst_paise is not None else None,
            "sgst_paise": int(row.sgst_paise) if row.sgst_paise is not None else None,
            "igst_paise": int(row.igst_paise) if row.igst_paise is not None else None,
            "grand_total_paise": (
                int(row.grand_total_paise) if row.grand_total_paise is not None else None
            ),
            "invoice_date": row.invoice_date.isoformat() if row.invoice_date else None,
            "due_date": row.due_date.isoformat() if row.due_date else None,
        }

    if tool_name == "get_po_and_grn":
        po = (await session.execute(_PO_HEADER_SQL, {"inv_id": invoice_id})).first()
        if po is None:
            return {"po": None, "po_lines": [], "grns": []}
        po_lines = (await session.execute(_PO_LINES_SQL, {"po_id": po.id})).all()
        grns = (await session.execute(_GRN_LIST_SQL, {"po_id": po.id})).all()
        received_rows = (await session.execute(_GRN_TOTALS_SQL, {"po_id": po.id})).all()
        received_map = {str(r.po_line_id): str(r.qty_received) for r in received_rows}
        return {
            "po": {
                "po_id": str(po.id),
                "po_number": po.po_number,
                "status": po.status,
                "currency": po.currency,
                "total_paise": int(po.total_paise),
                "ordered_on": po.ordered_on.isoformat(),
            },
            "po_lines": [
                {
                    "po_line_id": str(line.id),
                    "line_no": int(line.line_no),
                    "description": line.description[:120],
                    "qty": str(line.qty),
                    "unit_price_paise": int(line.unit_price_paise),
                    "qty_received": received_map.get(str(line.id), "0"),
                }
                for line in po_lines
            ],
            "grns": [
                {
                    "grn_number": g.grn_number,
                    "received_on": g.received_on.isoformat(),
                }
                for g in grns
            ],
        }

    if tool_name == "get_claims_and_evidence":
        rows = (await session.execute(_CLAIMS_EVIDENCE_SQL, {"inv_id": invoice_id})).all()
        return {
            "claims": [
                {
                    "claim_id": str(r.claim_id),
                    "field": r.field,
                    "line_no": r.line_no,
                    "value_raw": r.value_raw[:120],
                    "anchor_status": r.anchor_status,
                    "status": r.status,
                    "evidence_epoch": int(r.evidence_epoch),
                    "page_no": r.page_no,
                    "policy_chunk_id": str(r.policy_chunk_id) if r.policy_chunk_id else None,
                    "raw_text": r.raw_text[:200],
                }
                for r in rows
            ]
        }

    if tool_name == "search_policy":
        query = str(args["query"])
        limit = int(args.get("limit", 3))
        hits = await retrieve_policy_chunks(session, query=query, limit=limit)
        return {
            "query": query,
            "citations": [
                {
                    "chunk_id": str(h.chunk_id),
                    "code": h.code,
                    "version_no": h.version_no,
                    "citation_ref": h.citation_ref,
                    "snippet": h.snippet,
                    "score": round(h.score, 6),
                }
                for h in hits
            ],
        }

    if tool_name == "get_matching_snapshot":
        po = (await session.execute(_PO_HEADER_SQL, {"inv_id": invoice_id})).first()
        if po is None:
            return {"po_linked": False, "all_matched": False, "lines": []}
        received_rows = (await session.execute(_GRN_TOTALS_SQL, {"po_id": po.id})).all()
        recv_by_line: dict[str, Decimal] = {
            str(r.po_line_id): Decimal(str(r.qty_received)) for r in received_rows
        }
        line_rows = (await session.execute(_MATCH_LINES_SQL, {"inv_id": invoice_id})).all()
        lines_out: list[dict[str, Any]] = []
        all_ok = bool(line_rows)
        for lr in line_rows:
            po_line_key = str(lr.po_line_id) if lr.po_line_id else None
            recv_qty = recv_by_line.get(po_line_key, Decimal("0")) if po_line_key else Decimal("0")
            inv_qty = Decimal(str(lr.inv_qty))
            po_qty = Decimal(str(lr.po_qty)) if lr.po_qty is not None else None
            price_ok = lr.po_price_paise is not None and int(lr.inv_price_paise) == int(
                lr.po_price_paise
            )
            qty_ok = po_qty is not None and inv_qty == po_qty and inv_qty == recv_qty
            if not (price_ok and qty_ok):
                all_ok = False
            lines_out.append(
                {
                    "line_no": int(lr.line_no),
                    "price_match": price_ok,
                    "qty_match": qty_ok,
                    "inv_price_paise": int(lr.inv_price_paise),
                    "po_price_paise": (
                        int(lr.po_price_paise) if lr.po_price_paise is not None else None
                    ),
                    "inv_qty": str(inv_qty),
                    "qty_received": str(recv_qty),
                }
            )
        return {"po_linked": True, "all_matched": all_ok, "lines": lines_out}

    if tool_name == "get_audit_history":
        events = (await session.execute(_AUDIT_HISTORY_SQL, {"inv_id": invoice_id})).all()
        return {
            "events": [
                {
                    "event_type": ev.event_type,
                    "payload": dict(ev.payload) if isinstance(ev.payload, dict) else {},
                    "created_at": ev.created_at.isoformat(),
                }
                for ev in events
            ]
        }

    raise ValueError(f"Unsupported tool: {tool_name}")
