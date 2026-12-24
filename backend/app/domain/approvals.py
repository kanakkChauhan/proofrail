"""Pure domain guards for M8/D-025 approvals, role hierarchy, limits, and SoD."""

from dataclasses import dataclass
from uuid import UUID

from app.domain.errors import (
    ForbiddenError,
    IllegalTransitionError,
    PolicyMissingError,
    VersionConflictError,
)

ROLE_RANK: dict[str, int] = {
    "approver": 1,
    "controller": 2,
    "finance_director": 3,
}


@dataclass(frozen=True)
class PolicyClaimSnapshot:
    """One valid policy claim bound to an invoice evidence_epoch."""

    claim_id: UUID
    field: str
    value_raw: str
    evidence_epoch: int


@dataclass(frozen=True)
class ResolvedPolicyApproval:
    """Approval policy parameters resolved from epoch-matched claims."""

    required_role: str
    min_approvals: int
    citation_ref: str
    claim_ids: tuple[UUID, ...]


def resolve_policy_from_claims(
    claims: tuple[PolicyClaimSnapshot, ...],
    *,
    current_epoch: int,
) -> ResolvedPolicyApproval:
    """Resolve required role and quorum from valid policy claims in `current_epoch`."""
    matching = [
        c for c in claims if c.evidence_epoch == current_epoch and c.field.startswith("policy:")
    ]
    if not matching:
        raise PolicyMissingError(
            "No valid policy claims exist for the invoice's current evidence_epoch.",
            details={"evidence_epoch": current_epoch},
        )
    first = matching[0]
    lower_raw = first.value_raw.lower()
    if "finance_director" in lower_raw:
        role = "finance_director"
    elif "controller" in lower_raw:
        role = "controller"
    else:
        role = "approver"
    min_approvals = 2 if ("dual" in lower_raw or "2 approval" in lower_raw) else 1
    return ResolvedPolicyApproval(
        required_role=role,
        min_approvals=min_approvals,
        citation_ref=first.value_raw,
        claim_ids=tuple(c.claim_id for c in matching),
    )


def role_satisfies_requirement(*, actor_roles: set[str], required_role: str) -> bool:
    """Check role hierarchy (approver < controller < finance_director; no org_admin bypass)."""
    req_rank = ROLE_RANK.get(required_role)
    if req_rank is None:
        return required_role in actor_roles
    return any(ROLE_RANK.get(r, 0) >= req_rank for r in actor_roles)


def validate_approval_request_invoice_status(*, invoice_status: str) -> None:
    """Require invoice.status == 'READY_FOR_PAYMENT' to request an approval."""
    if invoice_status != "READY_FOR_PAYMENT":
        raise IllegalTransitionError(
            f"Approval requires READY_FOR_PAYMENT status (got {invoice_status}).",
            details={"reason": "invoice_not_ready_for_payment", "status": invoice_status},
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
    invoice_status: str | None = None,
    subject_type: str = "invoice",
    actor_roles: set[str] | None = None,
    required_role: str = "approver",
    grand_total_paise: int | None = None,
    approval_limit_paise: int | None = None,
    require_limit_row: bool = False,
    already_decided: bool,
) -> None:
    """Enforce SoD, epoch, status, role hierarchy, approval limit, and duplicate guards."""
    if actor_type == "agent" and decision == "approve":
        raise ForbiddenError("Agents cannot approve approvals.")
    if approval_status != "pending":
        raise IllegalTransitionError(
            f"Approval is already {approval_status}.",
            details={"reason": "approval_not_pending", "status": approval_status},
        )
    if subject_type == "invoice":
        if invoice_status is not None and invoice_status != "AWAITING_APPROVAL":
            raise IllegalTransitionError(
                f"Invoice must be AWAITING_APPROVAL to decide (got {invoice_status}).",
                details={"reason": "invoice_not_awaiting_approval", "status": invoice_status},
            )
        if approval_epoch != invoice_epoch:
            raise VersionConflictError(
                "Approval evidence_epoch no longer matches current invoice epoch.",
                details={"approval_epoch": approval_epoch, "invoice_epoch": invoice_epoch},
            )
        if actor_user_id is not None:
            if invoice_created_by is not None and actor_user_id == invoice_created_by:
                raise ForbiddenError("Segregation of duties: invoice creator cannot approve.")
            if invoice_extracted_by is not None and actor_user_id == invoice_extracted_by:
                raise ForbiddenError("Segregation of duties: invoice extractor cannot approve.")
    if already_decided:
        raise VersionConflictError("Duplicate approval decision for this user.")

    if actor_type == "human" and decision == "approve":
        if actor_roles is not None and not role_satisfies_requirement(
            actor_roles=actor_roles, required_role=required_role
        ):
            raise ForbiddenError(
                f"Role does not satisfy required_role '{required_role}'.",
                details={"reason": "insufficient_approval_role", "required_role": required_role},
            )
        if require_limit_row:
            if approval_limit_paise is None:
                raise ForbiddenError(
                    "No active approval_limits row configured for actor.",
                    details={"reason": "approval_limit_missing"},
                )
            if grand_total_paise is not None and grand_total_paise > approval_limit_paise:
                raise ForbiddenError(
                    "Invoice amount exceeds actor's active approval limit.",
                    details={"reason": "approval_limit_exceeded"},
                )
