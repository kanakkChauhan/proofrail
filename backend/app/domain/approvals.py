"""Pure domain rules for M8 approvals: segregation of duties, epochs, and policy claims."""

from dataclasses import dataclass
from uuid import UUID

from app.domain.errors import (
    ForbiddenError,
    IllegalTransitionError,
    PolicyMissingError,
    ValidationError,
    VersionConflictError,
)


@dataclass(frozen=True)
class PolicyClaimSnapshot:
    """Minimal policy claim view needed to resolve approval requirements."""

    claim_id: UUID
    field: str
    value_raw: str
    evidence_epoch: int


@dataclass(frozen=True)
class ResolvedApprovalPolicy:
    """Resolved approval tier from stored policy claims."""

    required_role: str
    min_approvals: int
    citation_ref: str | None
    claim_ids: tuple[UUID, ...]


def resolve_policy_from_claims(
    claims: tuple[PolicyClaimSnapshot, ...],
    *,
    current_epoch: int,
) -> ResolvedApprovalPolicy:
    """Resolve approval requirement strictly from valid policy claims at current_epoch."""
    epoch_claims = [c for c in claims if c.evidence_epoch == current_epoch]
    if not epoch_claims:
        raise PolicyMissingError(
            "No valid policy claims exist for the current invoice evidence_epoch.",
            details={"reason": "policy_claim_missing", "evidence_epoch": current_epoch},
        )

    claim_ids = tuple(c.claim_id for c in epoch_claims)
    citation_ref = epoch_claims[0].value_raw.strip() or None
    required_role = "approver"
    min_approvals = 1

    for claim in epoch_claims:
        raw = claim.value_raw.lower()
        if "cfo" in raw or "vp_finance" in raw or "finance_director" in raw:
            required_role = "finance_director"
        elif "controller" in raw:
            required_role = "controller"
        if "dual" in raw or "two approver" in raw or "2 approver" in raw:
            min_approvals = max(min_approvals, 2)

    return ResolvedApprovalPolicy(
        required_role=required_role,
        min_approvals=min_approvals,
        citation_ref=citation_ref,
        claim_ids=claim_ids,
    )


def validate_approval_decision_guards(
    *,
    actor_type: str,
    decision: str,
    actor_user_id: UUID | None,
    invoice_created_by: UUID | None,
    invoice_extracted_by: UUID | None,
    approval_status: str,
    approval_epoch: int,
    invoice_epoch: int,
    already_decided: bool,
) -> None:
    """Enforce SoD, agent prohibition, epoch match, and duplicate-decision guards."""
    if decision not in ("approve", "reject"):
        raise ValidationError(
            "Decision must be 'approve' or 'reject'.",
            details={"reason": "invalid_decision"},
        )
    if actor_type == "agent":
        raise ForbiddenError(
            "Agents may never approve or reject invoices.",
            details={"reason": "agent_approval_forbidden"},
        )
    if actor_type != "human" or actor_user_id is None:
        raise ForbiddenError(
            "Approval decisions require an authenticated human user.",
            details={"reason": "human_user_required"},
        )
    if approval_status != "pending":
        raise IllegalTransitionError(
            f"Approval is already {approval_status}.",
            details={"reason": "approval_not_pending", "status": approval_status},
        )
    if approval_epoch != invoice_epoch:
        raise VersionConflictError(
            "Invoice evidence_epoch changed; re-approval is required.",
            details={
                "reason": "stale_evidence_epoch",
                "approval_epoch": approval_epoch,
                "invoice_epoch": invoice_epoch,
            },
        )
    if decision == "approve":
        if invoice_created_by is not None and actor_user_id == invoice_created_by:
            raise ForbiddenError(
                "Segregation of duties: the user who created the invoice cannot approve it.",
                details={"reason": "sod_creator_cannot_approve"},
            )
        if invoice_extracted_by is not None and actor_user_id == invoice_extracted_by:
            raise ForbiddenError(
                "Segregation of duties: the user who extracted the invoice cannot approve it.",
                details={"reason": "sod_extractor_cannot_approve"},
            )
    if already_decided:
        raise VersionConflictError(
            "User has already recorded a decision on this approval.",
            details={"reason": "duplicate_decision"},
        )
