"""M8/D-025 approval routes for invoices and bank-change requests."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.domain.auth import Principal
from app.services import approvals as approvals_svc

router = APIRouter(prefix="/approvals", tags=["approvals"])

ApprovalReadPrincipal = Annotated[Principal, Depends(require_permission("invoice.read"))]
ApprovalDecidePrincipal = Annotated[Principal, Depends(require_permission("invoice.approve"))]
BcrReqPrincipal = Annotated[Principal, Depends(require_permission("bank_change.create"))]
BcrDecidePrincipal = Annotated[Principal, Depends(require_permission("bank_change.apply"))]


class ApprovalOut(BaseModel):
    """One approval aggregate."""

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


class DecisionRequest(BaseModel):
    """Human decision payload for an approval."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=1000)


def _to_out(r: approvals_svc.ApprovalRecord) -> ApprovalOut:
    return ApprovalOut(
        id=r.id,
        invoice_id=r.invoice_id,
        subject_type=r.subject_type,
        subject_id=r.subject_id,
        evidence_epoch=r.evidence_epoch,
        required_role=r.required_role,
        min_approvals=r.min_approvals,
        policy_citation_ref=r.policy_citation_ref,
        policy_claim_ids=r.policy_claim_ids,
        status=r.status,
        approvals_recorded=r.approvals_recorded,
    )


@router.get("", response_model=list[ApprovalOut])
async def list_approvals_route(
    _principal: ApprovalReadPrincipal,
    session: DbSession,
    invoice_id: UUID | None = None,
    subject_type: Literal["invoice", "bank_change_request"] | None = None,
    subject_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ApprovalOut]:
    """List approval records for the tenant, optionally filtered by invoice or subject."""
    records = await approvals_svc.list_approvals(
        session,
        invoice_id=invoice_id,
        subject_type=subject_type,
        subject_id=subject_id,
        limit=limit,
    )
    await session.commit()
    return [_to_out(r) for r in records]


@router.post(
    "/invoices/{invoice_id}/request",
    response_model=ApprovalOut,
    dependencies=[Depends(require_csrf)],
)
async def request_approval_route(
    invoice_id: UUID,
    principal: ApprovalDecidePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> ApprovalOut:
    """Create or reuse an approval bound to the invoice's current evidence_epoch."""
    record = await approvals_svc.request_invoice_approval(
        session,
        principal.org_id,
        invoice_id,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_out(record)


@router.post(
    "/bank-changes/{bcr_id}/request",
    response_model=ApprovalOut,
    dependencies=[Depends(require_csrf)],
)
async def request_bank_change_approval_route(
    bcr_id: UUID,
    principal: BcrReqPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> ApprovalOut:
    """Create or reuse a controller-tier approval bound to a bank-change request."""
    record = await approvals_svc.request_bank_change_approval(
        session,
        principal.org_id,
        bcr_id,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_out(record)


@router.post(
    "/{approval_id}/decide",
    response_model=ApprovalOut,
    dependencies=[Depends(require_csrf)],
)
async def decide_approval_route(
    approval_id: UUID,
    body: DecisionRequest,
    principal: ApprovalDecidePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> ApprovalOut:
    """Approve or reject an invoice approval."""
    record = await approvals_svc.decide_approval(
        session,
        principal.org_id,
        approval_id,
        decision=body.decision,
        reason=body.reason,
        actor_type="human",
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
        expected_subject_type="invoice",
    )
    await session.commit()
    return _to_out(record)


@router.post(
    "/bank-changes/{approval_id}/decide",
    response_model=ApprovalOut,
    dependencies=[Depends(require_csrf)],
)
async def decide_bank_change_approval_route(
    approval_id: UUID,
    body: DecisionRequest,
    principal: BcrDecidePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> ApprovalOut:
    """Approve or reject a bank-change approval."""
    record = await approvals_svc.decide_approval(
        session,
        principal.org_id,
        approval_id,
        decision=body.decision,
        reason=body.reason,
        actor_type="human",
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
        expected_subject_type="bank_change_request",
    )
    await session.commit()
    return _to_out(record)
