"""Run the guard for one invoice inside the caller's transaction.

Decide from claims and risk, move the invoice status only as the workflow allows, and
audit the decision. Re-running with the same inputs changes and records nothing.
"""

import inspect
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event
from app.domain.guard import ClaimView, GuardDecision, decide
from app.domain.invoice_workflow import next_status

EVENT_TYPE = "invoice.guarded"


class GuardConflictError(Exception):
    """The invoice changed while the guard was running; the job should retry."""


@dataclass(frozen=True)
class GuardOutcome:
    decision: GuardDecision
    from_status: str
    to_status: str | None
    audited: bool


def evaluate(
    status: str, claims: Iterable[ClaimView], risk_tier: str
) -> tuple[GuardDecision, str | None]:
    """Pure: the guard's verdict and the status it would move to (None means no move)."""
    decision = decide(claims, risk_tier=risk_tier)
    target = next_status(status, decision)
    return decision, (target if target != status else None)


def build_audit_kwargs(fn: Callable[..., Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """Match our audit values to the real append_audit_event parameters by name."""
    kwargs: dict[str, Any] = {}
    missing: list[str] = []
    for name, param in inspect.signature(fn).parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if name in values:
            kwargs[name] = values[name]
        elif param.default is inspect.Parameter.empty:
            missing.append(name)
    if missing:
        raise TypeError(
            f"cannot supply required audit parameters {missing}; "
            f"signature is {inspect.signature(fn)}"
        )
    return kwargs


_LOAD = text(
    """
    SELECT i.status AS status, i.row_version AS row_version, i.evidence_epoch AS epoch,
           (SELECT r.risk_tier FROM extraction_runs r
              JOIN document_versions v ON v.id = r.document_version_id
             WHERE v.document_id = i.source_document_id AND r.status = 'succeeded'
             ORDER BY r.created_at DESC LIMIT 1) AS risk_tier
    FROM invoices i WHERE i.id = :id FOR UPDATE OF i
    """
)
_CLAIMS = text("SELECT field, line_no, status, anchor_status FROM claims WHERE invoice_id = :id")
_SEEN = text(
    """
    SELECT count(*) FROM audit_events
    WHERE org_id = :org AND event_type = :et AND payload->>'invoice_id' = :inv
      AND payload->>'epoch' = :epoch AND payload->>'from' = :frm
      AND payload->>'verdict' = :verdict AND payload->>'reasons_key' = :rkey
    """
)
_MOVE = text(
    "UPDATE invoices SET status = :to, row_version = row_version + 1 "
    "WHERE id = :id AND row_version = :rv RETURNING id"
)
_FIND = text(
    "SELECT i.id FROM invoices i JOIN document_versions v ON v.document_id = i.source_document_id "
    "WHERE v.id = :v"
)


async def guard_invoice(
    session: AsyncSession,
    org_id: UUID,
    invoice_id: UUID,
    *,
    actor_ref: str = "system:guard",
    request_id: str | None = None,
) -> GuardOutcome | None:
    """Evaluate, move and audit. The caller owns the transaction and sets tenant context."""
    row = (await session.execute(_LOAD, {"id": invoice_id})).first()
    if row is None:
        return None
    claim_rows = (await session.execute(_CLAIMS, {"id": invoice_id})).all()
    claims = [ClaimView(r.field, r.line_no, r.status, r.anchor_status) for r in claim_rows]
    decision, target = evaluate(row.status, claims, row.risk_tier or "")
    payload: dict[str, Any] = {
        "invoice_id": str(invoice_id),
        "verdict": decision.verdict.value,
        "reasons": list(decision.reasons),
        "reasons_key": ",".join(decision.reasons),
        "from": row.status,
        "to": target or row.status,
        "epoch": str(row.epoch),
    }
    seen = (
        await session.execute(
            _SEEN,
            {
                "org": org_id,
                "et": EVENT_TYPE,
                "inv": str(invoice_id),
                "epoch": payload["epoch"],
                "frm": row.status,
                "verdict": payload["verdict"],
                "rkey": payload["reasons_key"],
            },
        )
    ).scalar_one()
    if seen and target is None:
        return GuardOutcome(decision, row.status, None, False)
    if target is not None:
        moved = await session.execute(
            _MOVE, {"to": target, "id": invoice_id, "rv": row.row_version}
        )
        if moved.first() is None:
            raise GuardConflictError("invoice changed during the guard")
    if seen:
        return GuardOutcome(decision, row.status, target, False)
    now = datetime.now(UTC)
    json.dumps(payload)  # fail early if the payload is not plain JSON
    values: dict[str, Any] = {
        "session": session,
        "db": session,
        "org_id": org_id,
        "organization_id": org_id,
        "event_type": EVENT_TYPE,
        "action": EVENT_TYPE,
        "type": EVENT_TYPE,
        "kind": EVENT_TYPE,
        "entity_type": "invoice",
        "subject_type": "invoice",
        "target_type": "invoice",
        "resource_type": "invoice",
        "entity_id": invoice_id,
        "subject_id": invoice_id,
        "target_id": invoice_id,
        "resource_id": invoice_id,
        "invoice_id": invoice_id,
        "payload": payload,
        "details": payload,
        "data": payload,
        "metadata": payload,
        "actor_type": "system",
        "actor_kind": "system",
        "actor": "system",
        "actor_ref": actor_ref,
        "request_id": request_id if request_id is not None else f"guard:{invoice_id}",
        "actor_label": "system:guard",
        "actor_id": None,
        "user_id": None,
        "occurred_at": now,
        "created_at": now,
        "at": now,
    }
    result = append_audit_event(**build_audit_kwargs(append_audit_event, values))
    if inspect.isawaitable(result):
        await result
    return GuardOutcome(decision, row.status, target, True)


async def guard_document_version(
    session: AsyncSession, org_id: UUID, version_id: UUID
) -> GuardOutcome | None:
    """Guard the invoice created from a document version, if there is one."""
    invoice_id = (await session.execute(_FIND, {"v": version_id})).scalar_one_or_none()
    if invoice_id is None:
        return None
    return await guard_invoice(session, org_id, invoice_id)
