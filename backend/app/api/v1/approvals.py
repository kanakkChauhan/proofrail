"""M8 approval routes: request, list, and decide with CSRF + RBAC."""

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


class ApprovalOut(BaseModel):
    """One approval aggregate."""

    id: UUID
    invoice_id: UUID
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


@router.get("", response_model=list[ApprovalOut])
async def list_approvals_route(
    _principal: ApprovalReadPrincipal,
    session: DbSession,
    invoice_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ApprovalOut]:
    """List approval records for the tenant, optionally filtered by invoice."""
    records = await approvals_svc.list_approvals(session, invoice_id=invoice_id, limit=limit)
    await session.commit()
    return [
        ApprovalOut(
            id=r.id,
            invoice_id=r.invoice_id,
            evidence_epoch=r.evidence_epoch,
            required_role=r.required_role,
            min_approvals=r.min_approvals,
            policy_citation_ref=r.policy_citation_ref,
            policy_claim_ids=r.policy_claim_ids,
            status=r.status,
            approvals_recorded=r.approvals_recorded,
        )
        for r in records
    ]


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
    return ApprovalOut(
        id=record.id,
        invoice_id=record.invoice_id,
        evidence_epoch=record.evidence_epoch,
        required_role=record.required_role,
        min_approvals=record.min_approvals,
        policy_citation_ref=record.policy_citation_ref,
        policy_claim_ids=record.policy_claim_ids,
        status=record.status,
        approvals_recorded=record.approvals_recorded,
    )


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
    """Approve or reject an approval with SoD, epoch, and duplicate-decision guards."""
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
    )
    await session.commit()
    return ApprovalOut(
        id=record.id,
        invoice_id=record.invoice_id,
        evidence_epoch=record.evidence_epoch,
        required_role=record.required_role,
        min_approvals=record.min_approvals,
        policy_citation_ref=record.policy_citation_ref,
        policy_claim_ids=record.policy_claim_ids,
        status=record.status,
        approvals_recorded=record.approvals_recorded,
    )
