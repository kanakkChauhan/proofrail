"""Transactional service for M8/D-025 approvals, SoD, role hierarchy, limits, and audit."""

import json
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
    validate_approval_request_invoice_status,
)
from app.domain.errors import ForbiddenError, NotFoundError, VersionConflictError

APPROVAL_REQUESTED_EVENT = "invoice.approval_requested"
APPROVAL_APPROVED_EVENT = "invoice.approved"
APPROVAL_REJECTED_EVENT = "invoice.rejected"


@dataclass(frozen=True)
class ApprovalRecord:
    """Summary of one approval aggregate."""

    id: UUID
    invoice_id: UUID | None
    subject_type: str
    subject_id: UUID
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
           v.grand_total_paise,
           (
               SELECT dv.uploaded_by
               FROM public.document_versions AS dv
               WHERE dv.document_id = i.source_document_id
               ORDER BY dv.version_no DESC
               LIMIT 1
           ) AS extracted_by
    FROM public.invoices AS i
    JOIN public.documents AS d ON d.id = i.source_document_id
    LEFT JOIN public.invoice_versions AS v ON v.id = i.current_version_id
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
    SELECT id, org_id, invoice_id, subject_type, subject_id, evidence_epoch,
           required_role, min_approvals, policy_citation_ref, policy_claim_ids,
           status, created_by
    FROM public.approvals
    WHERE subject_type = 'invoice'
      AND subject_id = :invoice_id
      AND evidence_epoch = :epoch
      AND status IN ('pending', 'approved')
      AND consumed_at IS NULL
    ORDER BY created_at DESC
    LIMIT 1
    FOR UPDATE
    """
)

_INSERT_APPROVAL = text(
    """
    INSERT INTO public.approvals (
        org_id, invoice_id, subject_type, subject_id, evidence_epoch,
        required_role, min_approvals, policy_citation_ref, policy_claim_ids,
        status, created_by
    )
    VALUES (
        :org_id, :invoice_id, :subject_type, :subject_id, :epoch,
        :required_role, :min_approvals, :citation_ref, CAST(:claim_ids AS jsonb),
        'pending', :created_by
    )
    RETURNING id, org_id, invoice_id, subject_type, subject_id, evidence_epoch,
              required_role, min_approvals, policy_citation_ref, policy_claim_ids,
              status, created_by
    """
)

_LOAD_APPROVAL_BY_ID = text(
    """
    SELECT id, org_id, invoice_id, subject_type, subject_id, evidence_epoch,
           required_role, min_approvals, policy_citation_ref, policy_claim_ids,
           status, created_by, consumed_at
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

_COUNT_DISTINCT_APPROVED = text(
    """
    SELECT count(DISTINCT actor_user_id)
    FROM public.approval_decisions
    WHERE approval_id = :approval_id
      AND decision = 'approved'
      AND actor_user_id IS NOT NULL
    """
)

_LOAD_ACTOR_ROLES = text(
    """
    SELECT role_key FROM public.user_roles WHERE user_id = :user_id
    """
)

_LOAD_APPROVAL_LIMIT = text(
    """
    SELECT limit_paise
    FROM public.approval_limits
    WHERE user_id = :user_id
      AND valid_during @> CAST(:now AS timestamptz)
    ORDER BY limit_paise DESC
    LIMIT 1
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
    SET status = :status, row_version = row_version + 1
    WHERE id = :invoice_id
    """
)

_LIST_APPROVALS = text(
    """
    SELECT a.id, a.invoice_id, a.subject_type, a.subject_id, a.evidence_epoch,
           a.required_role, a.min_approvals, a.policy_citation_ref,
           a.policy_claim_ids, a.status, a.created_by,
           COALESCE((
               SELECT count(DISTINCT d.actor_user_id)
               FROM public.approval_decisions AS d
               WHERE d.approval_id = a.id
                 AND d.decision = 'approved'
                 AND d.actor_user_id IS NOT NULL
           ), 0) AS approvals_recorded
    FROM public.approvals AS a
    WHERE (CAST(:invoice_id AS uuid) IS NULL OR a.invoice_id = CAST(:invoice_id AS uuid))
      AND (CAST(:subject_type AS text) IS NULL OR a.subject_type = CAST(:subject_type AS text))
      AND (CAST(:subject_id AS uuid) IS NULL OR a.subject_id = CAST(:subject_id AS uuid))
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
    """Create or reuse an approval bound to READY_FOR_PAYMENT + current epoch."""
    inv = (await session.execute(_LOCK_INVOICE, {"invoice_id": invoice_id})).first()
    if inv is None:
        raise NotFoundError("Invoice not found.")

    epoch = int(inv.evidence_epoch)
    existing = (
        await session.execute(_FIND_APPROVAL_FOR_EPOCH, {"invoice_id": invoice_id, "epoch": epoch})
    ).first()
    if existing is not None:
        count = int(
            (
                await session.execute(_COUNT_DISTINCT_APPROVED, {"approval_id": existing.id})
            ).scalar_one()
        )
        return ApprovalRecord(
            id=existing.id,
            invoice_id=existing.invoice_id,
            subject_type=str(existing.subject_type),
            subject_id=existing.subject_id,
            evidence_epoch=int(existing.evidence_epoch),
            required_role=str(existing.required_role),
            min_approvals=int(existing.min_approvals),
            policy_citation_ref=existing.policy_citation_ref,
            policy_claim_ids=list(existing.policy_claim_ids or []),
            status=str(existing.status),
            approvals_recorded=count,
            created_by=existing.created_by,
        )

    validate_approval_request_invoice_status(invoice_status=str(inv.status))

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
    claim_id_strs = [str(cid) for cid in resolved.claim_ids]

    try:
        row = (
            await session.execute(
                _INSERT_APPROVAL,
                {
                    "org_id": org_id,
                    "invoice_id": invoice_id,
                    "subject_type": "invoice",
                    "subject_id": invoice_id,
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
        subject_type=str(row.subject_type),
        subject_id=row.subject_id,
        evidence_epoch=int(row.evidence_epoch),
        required_role=str(row.required_role),
        min_approvals=int(row.min_approvals),
        policy_citation_ref=row.policy_citation_ref,
        policy_claim_ids=list(row.policy_claim_ids or []),
        status=str(row.status),
        approvals_recorded=0,
        created_by=row.created_by,
    )


async def request_bank_change_approval(
    session: AsyncSession,
    org_id: UUID,
    bcr_id: UUID,
    *,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
) -> ApprovalRecord:
    """Create or reuse a controller-tier approval bound to a bank_change_request."""
    bcr = (
        await session.execute(
            text(
                "SELECT id, state, row_version FROM public.bank_change_requests "
                "WHERE id = :bcr_id FOR UPDATE"
            ),
            {"bcr_id": bcr_id},
        )
    ).first()
    if bcr is None:
        raise NotFoundError("Bank-change request not found.")

    epoch = int(bcr.row_version)
    existing = (
        await session.execute(
            text(
                "SELECT id, org_id, invoice_id, subject_type, subject_id, evidence_epoch, "
                "required_role, min_approvals, policy_citation_ref, policy_claim_ids, "
                "status, created_by "
                "FROM public.approvals "
                "WHERE subject_type = 'bank_change_request' AND subject_id = :bcr_id "
                "AND status IN ('pending', 'approved') AND consumed_at IS NULL "
                "ORDER BY created_at DESC LIMIT 1 FOR UPDATE"
            ),
            {"bcr_id": bcr_id},
        )
    ).first()
    if existing is not None:
        count = int(
            (
                await session.execute(_COUNT_DISTINCT_APPROVED, {"approval_id": existing.id})
            ).scalar_one()
        )
        return ApprovalRecord(
            id=existing.id,
            invoice_id=existing.invoice_id,
            subject_type=str(existing.subject_type),
            subject_id=existing.subject_id,
            evidence_epoch=int(existing.evidence_epoch),
            required_role=str(existing.required_role),
            min_approvals=int(existing.min_approvals),
            policy_citation_ref=existing.policy_citation_ref,
            policy_claim_ids=list(existing.policy_claim_ids or []),
            status=str(existing.status),
            approvals_recorded=count,
            created_by=existing.created_by,
        )

    now = datetime.now(UTC)
    row = (
        await session.execute(
            _INSERT_APPROVAL,
            {
                "org_id": org_id,
                "invoice_id": None,
                "subject_type": "bank_change_request",
                "subject_id": bcr_id,
                "epoch": epoch,
                "required_role": "controller",
                "min_approvals": 1,
                "citation_ref": "BANK-CHANGE-POLICY",
                "claim_ids": "[]",
                "created_by": actor_user_id,
            },
        )
    ).first()
    if row is None:
        raise RuntimeError("Failed to insert bank-change approval.")

    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.bank_change_approval_requested",
        actor_ref=actor_ref,
        subject_type="bank_change_request",
        subject_id=bcr_id,
        payload={"approval_id": str(row.id), "required_role": "controller"},
        request_id=request_id,
        created_at=now,
    )
    return ApprovalRecord(
        id=row.id,
        invoice_id=None,
        subject_type="bank_change_request",
        subject_id=bcr_id,
        evidence_epoch=epoch,
        required_role="controller",
        min_approvals=1,
        policy_citation_ref="BANK-CHANGE-POLICY",
        policy_claim_ids=[],
        status="pending",
        approvals_recorded=0,
        created_by=actor_user_id,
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
    expected_subject_type: str | None = None,
) -> ApprovalRecord:
    """Record an append-only decision with SoD, epoch, role hierarchy, limit, and status guards."""
    appr = (await session.execute(_LOAD_APPROVAL_BY_ID, {"approval_id": approval_id})).first()
    if appr is None:
        raise NotFoundError("Approval not found.")
    if appr.consumed_at is not None:
        raise VersionConflictError("Approval has already been consumed.")

    subject_type = str(appr.subject_type)
    subject_id: UUID = appr.subject_id
    if expected_subject_type is not None and subject_type != expected_subject_type:
        raise ForbiddenError(
            f"Approval subject_type '{subject_type}' does not match route.",
            details={"subject_type": subject_type},
        )

    inv_status: str | None = None
    inv_epoch: int | None = None
    doc_created_by: UUID | None = None
    extracted_by: UUID | None = None
    grand_total_paise: int | None = None
    bcr_requested_by: UUID | None = None

    if subject_type == "invoice":
        assert appr.invoice_id is not None
        inv = (await session.execute(_LOCK_INVOICE, {"invoice_id": appr.invoice_id})).first()
        if inv is None:
            raise NotFoundError("Invoice not found.")
        inv_status = str(inv.status)
        inv_epoch = int(inv.evidence_epoch)
        doc_created_by = inv.doc_created_by
        extracted_by = inv.extracted_by
        if inv.grand_total_paise is not None:
            grand_total_paise = int(inv.grand_total_paise)
    else:
        bcr_audit = (
            await session.execute(
                text(
                    "SELECT payload->>'requested_by' AS requested_by FROM public.audit_events "
                    "WHERE subject_type = 'bank_change_request' AND subject_id = :sid "
                    "AND event_type = 'vendor.bank_change_requested' ORDER BY seq ASC LIMIT 1"
                ),
                {"sid": subject_id},
            )
        ).first()
        if bcr_audit and bcr_audit.requested_by:
            try:
                bcr_requested_by = UUID(str(bcr_audit.requested_by))
            except ValueError:
                bcr_requested_by = None

    now = datetime.now(UTC)
    actor_roles: set[str] = set()
    limit_paise: int | None = None
    if actor_user_id is not None:
        role_rows = (await session.execute(_LOAD_ACTOR_ROLES, {"user_id": actor_user_id})).all()
        actor_roles = {str(r.role_key) for r in role_rows}
        lim_row = (
            await session.execute(_LOAD_APPROVAL_LIMIT, {"user_id": actor_user_id, "now": now})
        ).first()
        if lim_row is not None:
            limit_paise = int(lim_row.limit_paise)

    already = False
    if actor_user_id is not None:
        already = (
            await session.execute(
                _CHECK_EXISTING_DECISION,
                {"approval_id": approval_id, "user_id": actor_user_id},
            )
        ).first() is not None

    is_bcr_requester = (
        subject_type == "bank_change_request"
        and actor_user_id is not None
        and bcr_requested_by == actor_user_id
    )
    if is_bcr_requester:
        raise ForbiddenError(
            "Segregation of duties: requester cannot decide their own bank-change approval.",
            details={"reason": "sod_bank_change_requester"},
        )

    validate_approval_decision_guards(
        actor_type=actor_type,
        decision=decision,
        actor_user_id=actor_user_id,
        invoice_created_by=doc_created_by,
        invoice_extracted_by=extracted_by,
        approval_status=str(appr.status),
        approval_epoch=int(appr.evidence_epoch),
        invoice_epoch=inv_epoch if inv_epoch is not None else int(appr.evidence_epoch),
        invoice_status=inv_status,
        subject_type=subject_type,
        actor_roles=actor_roles,
        required_role=str(appr.required_role),
        grand_total_paise=grand_total_paise,
        approval_limit_paise=limit_paise,
        require_limit_row=True,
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
        (await session.execute(_COUNT_DISTINCT_APPROVED, {"approval_id": approval_id})).scalar_one()
    )

    if recorded_decision == "rejected":
        next_appr_status = "rejected"
        next_inv_status = "EXCEPTION"
        audit_event = APPROVAL_REJECTED_EVENT
    elif approved_count >= int(appr.min_approvals):
        next_appr_status = "approved"
        next_inv_status = "APPROVED"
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
    if subject_type == "invoice" and appr.invoice_id is not None:
        await session.execute(
            _UPDATE_INVOICE_STATUS,
            {"invoice_id": appr.invoice_id, "status": next_inv_status},
        )

    await append_audit_event(
        session,
        org_id=org_id,
        event_type=audit_event,
        actor_ref=actor_ref,
        subject_type=subject_type,
        subject_id=subject_id,
        payload={
            "approval_id": str(approval_id),
            "subject_type": subject_type,
            "subject_id": str(subject_id),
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
        subject_type=subject_type,
        subject_id=subject_id,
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
    subject_type: str | None = None,
    subject_id: UUID | None = None,
    limit: int = 50,
) -> list[ApprovalRecord]:
    """List approval records visible under tenant RLS."""
    rows = (
        await session.execute(
            _LIST_APPROVALS,
            {
                "invoice_id": invoice_id,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "limit": limit,
            },
        )
    ).all()
    return [
        ApprovalRecord(
            id=r.id,
            invoice_id=r.invoice_id,
            subject_type=str(r.subject_type),
            subject_id=r.subject_id,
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
