"""Transactional service for M8 approvals, SoD enforcement, epoch gating, and audit."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event
from app.domain.approvals import (
    PolicyClaimSnapshot,
    resolve_policy_from_claims,
    validate_approval_decision_guards,
)
from app.domain.errors import NotFoundError, VersionConflictError

APPROVAL_REQUESTED_EVENT = "invoice.approval_requested"
APPROVAL_APPROVED_EVENT = "invoice.approved"
APPROVAL_REJECTED_EVENT = "invoice.rejected"


@dataclass(frozen=True)
class ApprovalRecord:
    """Summary of one approval aggregate."""

    id: UUID
    invoice_id: UUID
    evidence_epoch: int
    required_role: str
    min_approvals: int
    policy_citation_ref: str | None
    policy_claim_ids: list[str]
    status: str
    approvals_recorded: int
    created_by: UUID | None


_LOCK_INVOICE = text(
    """
    SELECT i.id,
           i.status,
           i.evidence_epoch,
           i.source_document_id,
           d.created_by AS doc_created_by,
           (
               SELECT dv.uploaded_by
               FROM public.document_versions AS dv
               WHERE dv.document_id = i.source_document_id
               ORDER BY dv.version_no DESC
               LIMIT 1
           ) AS extracted_by
    FROM public.invoices AS i
    JOIN public.documents AS d ON d.id = i.source_document_id
    WHERE i.id = :invoice_id
    FOR UPDATE OF i
    """
)

_LOAD_POLICY_CLAIMS = text(
    """
    SELECT id AS claim_id, field, value_raw, evidence_epoch
    FROM public.claims
    WHERE invoice_id = :invoice_id
      AND status = 'valid'
      AND evidence_epoch = :epoch
      AND field LIKE 'policy:%'
    ORDER BY created_at ASC
    """
)

_FIND_APPROVAL_FOR_EPOCH = text(
    """
    SELECT id, org_id, invoice_id, evidence_epoch, required_role, min_approvals,
           policy_citation_ref, policy_claim_ids, status, created_by
    FROM public.approvals
    WHERE invoice_id = :invoice_id
      AND evidence_epoch = :epoch
      AND status IN ('pending', 'approved')
    ORDER BY created_at DESC
    LIMIT 1
    FOR UPDATE
    """
)

_INSERT_APPROVAL = text(
    """
    INSERT INTO public.approvals (
        org_id, invoice_id, evidence_epoch, required_role, min_approvals,
        policy_citation_ref, policy_claim_ids, status, created_by
    )
    VALUES (
        :org_id, :invoice_id, :epoch, :required_role, :min_approvals,
        :citation_ref, CAST(:claim_ids AS jsonb), 'pending', :created_by
    )
    RETURNING id, org_id, invoice_id, evidence_epoch, required_role, min_approvals,
              policy_citation_ref, policy_claim_ids, status, created_by
    """
)

_LOAD_APPROVAL_BY_ID = text(
    """
    SELECT id, org_id, invoice_id, evidence_epoch, required_role, min_approvals,
           policy_citation_ref, policy_claim_ids, status, created_by
    FROM public.approvals
    WHERE id = :approval_id
    FOR UPDATE
    """
)

_CHECK_EXISTING_DECISION = text(
    """
    SELECT 1 FROM public.approval_decisions
    WHERE approval_id = :approval_id AND actor_user_id = :user_id
    LIMIT 1
    """
)

_COUNT_APPROVED_DECISIONS = text(
    """
    SELECT count(*) FROM public.approval_decisions
    WHERE approval_id = :approval_id AND decision = 'approved'
    """
)

_INSERT_DECISION = text(
    """
    INSERT INTO public.approval_decisions (
        org_id, approval_id, invoice_id, evidence_epoch,
        actor_type, actor_user_id, actor_ref, decision, reason
    )
    VALUES (
        :org_id, :approval_id, :invoice_id, :epoch,
        :actor_type, :actor_user_id, :actor_ref, :decision, :reason
    )
    """
)

_UPDATE_APPROVAL_STATUS = text(
    """
    UPDATE public.approvals
    SET status = :status, decided_at = :decided_at
    WHERE id = :approval_id
    """
)

_UPDATE_INVOICE_STATUS = text(
    """
    UPDATE public.invoices
    SET status = :status
    WHERE id = :invoice_id
    """
)

_LIST_APPROVALS = text(
    """
    SELECT a.id, a.invoice_id, a.evidence_epoch, a.required_role, a.min_approvals,
           a.policy_citation_ref, a.policy_claim_ids, a.status, a.created_by,
           COALESCE((
               SELECT count(*) FROM public.approval_decisions AS d
               WHERE d.approval_id = a.id AND d.decision = 'approved'
           ), 0) AS approvals_recorded
    FROM public.approvals AS a
    WHERE (CAST(:invoice_id AS uuid) IS NULL OR a.invoice_id = CAST(:invoice_id AS uuid))
    ORDER BY a.created_at DESC
    LIMIT CAST(:limit AS integer)
    """
)


async def request_invoice_approval(
    session: AsyncSession,
    org_id: UUID,
    invoice_id: UUID,
    *,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
) -> ApprovalRecord:
    """Create or reuse a pending/approved approval bound to the invoice's current epoch."""
    inv = (await session.execute(_LOCK_INVOICE, {"invoice_id": invoice_id})).first()
    if inv is None:
        raise NotFoundError("Invoice not found.")

    epoch = int(inv.evidence_epoch)
    claim_rows = (
        await session.execute(_LOAD_POLICY_CLAIMS, {"invoice_id": invoice_id, "epoch": epoch})
    ).all()
    snapshots = tuple(
        PolicyClaimSnapshot(
            claim_id=r.claim_id,
            field=str(r.field),
            value_raw=str(r.value_raw),
            evidence_epoch=int(r.evidence_epoch),
        )
        for r in claim_rows
    )
    resolved = resolve_policy_from_claims(snapshots, current_epoch=epoch)

    existing = (
        await session.execute(_FIND_APPROVAL_FOR_EPOCH, {"invoice_id": invoice_id, "epoch": epoch})
    ).first()
    if existing is not None:
        count = int(
            (
                await session.execute(_COUNT_APPROVED_DECISIONS, {"approval_id": existing.id})
            ).scalar_one()
        )
        return ApprovalRecord(
            id=existing.id,
            invoice_id=existing.invoice_id,
            evidence_epoch=int(existing.evidence_epoch),
            required_role=str(existing.required_role),
            min_approvals=int(existing.min_approvals),
            policy_citation_ref=existing.policy_citation_ref,
            policy_claim_ids=list(existing.policy_claim_ids or []),
            status=str(existing.status),
            approvals_recorded=count,
            created_by=existing.created_by,
        )

    claim_id_strs = [str(cid) for cid in resolved.claim_ids]
    import json

    try:
        row = (
            await session.execute(
                _INSERT_APPROVAL,
                {
                    "org_id": org_id,
                    "invoice_id": invoice_id,
                    "epoch": epoch,
                    "required_role": resolved.required_role,
                    "min_approvals": resolved.min_approvals,
                    "citation_ref": resolved.citation_ref,
                    "claim_ids": json.dumps(claim_id_strs),
                    "created_by": actor_user_id,
                },
            )
        ).first()
    except IntegrityError as exc:
        raise VersionConflictError(
            "An active approval already exists for this invoice epoch."
        ) from exc
    if row is None:
        raise RuntimeError("Failed to insert approval record.")

    if str(inv.status) not in ("READY_FOR_PAYMENT", "PAID_VERIFIED"):
        await session.execute(
            _UPDATE_INVOICE_STATUS, {"invoice_id": invoice_id, "status": "AWAITING_APPROVAL"}
        )

    await append_audit_event(
        session,
        org_id=org_id,
        event_type=APPROVAL_REQUESTED_EVENT,
        actor_ref=actor_ref,
        subject_type="invoice",
        subject_id=invoice_id,
        payload={
            "approval_id": str(row.id),
            "invoice_id": str(invoice_id),
            "evidence_epoch": epoch,
            "required_role": resolved.required_role,
            "min_approvals": resolved.min_approvals,
            "policy_citation_ref": resolved.citation_ref,
        },
        request_id=request_id,
        created_at=datetime.now(UTC),
    )
    return ApprovalRecord(
        id=row.id,
        invoice_id=row.invoice_id,
        evidence_epoch=int(row.evidence_epoch),
        required_role=str(row.required_role),
        min_approvals=int(row.min_approvals),
        policy_citation_ref=row.policy_citation_ref,
        policy_claim_ids=list(row.policy_claim_ids or []),
        status=str(row.status),
        approvals_recorded=0,
        created_by=row.created_by,
    )


async def decide_approval(
    session: AsyncSession,
    org_id: UUID,
    approval_id: UUID,
    *,
    decision: str,
    reason: str | None,
    actor_type: str,
    actor_user_id: UUID | None,
    actor_ref: str,
    request_id: str,
) -> ApprovalRecord:
    """Record an append-only decision with SoD, epoch, and duplicate guards."""
    appr = (await session.execute(_LOAD_APPROVAL_BY_ID, {"approval_id": approval_id})).first()
    if appr is None:
        raise NotFoundError("Approval not found.")

    inv = (await session.execute(_LOCK_INVOICE, {"invoice_id": appr.invoice_id})).first()
    if inv is None:
        raise NotFoundError("Invoice not found.")

    already = False
    if actor_user_id is not None:
        already = (
            await session.execute(
                _CHECK_EXISTING_DECISION,
                {"approval_id": approval_id, "user_id": actor_user_id},
            )
        ).first() is not None

    validate_approval_decision_guards(
        actor_type=actor_type,
        decision=decision,
        actor_user_id=actor_user_id,
        invoice_created_by=inv.doc_created_by,
        invoice_extracted_by=inv.extracted_by,
        approval_status=str(appr.status),
        approval_epoch=int(appr.evidence_epoch),
        invoice_epoch=int(inv.evidence_epoch),
        already_decided=already,
    )

    recorded_decision = "approved" if decision == "approve" else "rejected"
    try:
        await session.execute(
            _INSERT_DECISION,
            {
                "org_id": org_id,
                "approval_id": approval_id,
                "invoice_id": appr.invoice_id,
                "epoch": int(appr.evidence_epoch),
                "actor_type": actor_type,
                "actor_user_id": actor_user_id,
                "actor_ref": actor_ref,
                "decision": recorded_decision,
                "reason": reason.strip() if reason and reason.strip() else None,
            },
        )
    except IntegrityError as exc:
        raise VersionConflictError("Duplicate decision recorded for this approval.") from exc

    approved_count = int(
        (
            await session.execute(_COUNT_APPROVED_DECISIONS, {"approval_id": approval_id})
        ).scalar_one()
    )
    now = datetime.now(UTC)

    if recorded_decision == "rejected":
        next_appr_status = "rejected"
        next_inv_status = "EXCEPTION"
        audit_event = APPROVAL_REJECTED_EVENT
    elif approved_count >= int(appr.min_approvals):
        next_appr_status = "approved"
        next_inv_status = "READY_FOR_PAYMENT"
        audit_event = APPROVAL_APPROVED_EVENT
    else:
        next_appr_status = "pending"
        next_inv_status = "AWAITING_APPROVAL"
        audit_event = APPROVAL_APPROVED_EVENT

    await session.execute(
        _UPDATE_APPROVAL_STATUS,
        {
            "approval_id": approval_id,
            "status": next_appr_status,
            "decided_at": now if next_appr_status != "pending" else None,
        },
    )
    await session.execute(
        _UPDATE_INVOICE_STATUS,
        {"invoice_id": appr.invoice_id, "status": next_inv_status},
    )

    await append_audit_event(
        session,
        org_id=org_id,
        event_type=audit_event,
        actor_ref=actor_ref,
        subject_type="invoice",
        subject_id=appr.invoice_id,
        payload={
            "approval_id": str(approval_id),
            "invoice_id": str(appr.invoice_id),
            "evidence_epoch": int(appr.evidence_epoch),
            "decision": recorded_decision,
            "approval_status": next_appr_status,
            "approvals_recorded": approved_count,
            "min_approvals": int(appr.min_approvals),
            "reason": reason,
        },
        request_id=request_id,
        created_at=now,
    )

    return ApprovalRecord(
        id=appr.id,
        invoice_id=appr.invoice_id,
        evidence_epoch=int(appr.evidence_epoch),
        required_role=str(appr.required_role),
        min_approvals=int(appr.min_approvals),
        policy_citation_ref=appr.policy_citation_ref,
        policy_claim_ids=list(appr.policy_claim_ids or []),
        status=next_appr_status,
        approvals_recorded=approved_count,
        created_by=appr.created_by,
    )


async def list_approvals(
    session: AsyncSession,
    *,
    invoice_id: UUID | None = None,
    limit: int = 50,
) -> list[ApprovalRecord]:
    """List approval records visible under tenant RLS."""
    rows = (
        await session.execute(_LIST_APPROVALS, {"invoice_id": invoice_id, "limit": limit})
    ).all()
    return [
        ApprovalRecord(
            id=r.id,
            invoice_id=r.invoice_id,
            evidence_epoch=int(r.evidence_epoch),
            required_role=str(r.required_role),
            min_approvals=int(r.min_approvals),
            policy_citation_ref=r.policy_citation_ref,
            policy_claim_ids=list(r.policy_claim_ids or []),
            status=str(r.status),
            approvals_recorded=int(r.approvals_recorded),
            created_by=r.created_by,
        )
        for r in rows
    ]
