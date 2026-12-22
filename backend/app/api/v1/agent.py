"""Read/propose-only agent investigation and human review HTTP routes (M7)."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agent.fake_gateway import OFFLINE_AGENT_MODEL_ID, build_default_offline_agent_gateway
from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.domain.auth import Principal
from app.domain.errors import NotFoundError
from app.services import agent_run as agent_svc

router = APIRouter(prefix="/agent", tags=["agent"])

AgentReadPrincipal = Annotated[Principal, Depends(require_permission("agent.read"))]
AgentRunPrincipal = Annotated[Principal, Depends(require_permission("agent.run"))]
AgentReviewPrincipal = Annotated[Principal, Depends(require_permission("agent.review"))]


class InvestigateRequest(BaseModel):
    """Optional parameters for launching an offline/configured read-only investigation."""

    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=6, ge=1, le=20)
    budget_cap_micro_usd: int = Field(default=100_000, ge=0, le=10_000_000)


class InvestigationOut(BaseModel):
    """Summary returned when an agent investigation completes or stops safely."""

    run_id: UUID
    invoice_id: UUID
    evidence_epoch: int
    model_id: str
    status: str
    step_count: int
    input_tokens: int
    output_tokens: int
    cost_micro_usd: int
    error_code: str | None
    final_summary: str | None
    proposal_id: UUID | None
    proposal_type: str | None
    proposal_status: str | None
    guard_status: str | None
    cited_claim_ids: list[str]
    cited_policy_refs: list[str]


class AgentStepOut(BaseModel):
    """One append-only step trace entry."""

    step_no: int
    step_type: str
    tool_name: str | None
    args_json: dict[str, Any]
    output_json: dict[str, Any]
    status: str
    error_code: str | None
    input_tokens: int
    output_tokens: int
    cost_micro_usd: int
    latency_ms: int


class AgentProposalOut(BaseModel):
    """Non-executing agent recommendation."""

    id: UUID
    agent_run_id: UUID
    invoice_id: UUID
    evidence_epoch: int
    proposal_type: str
    summary: str
    rationale: str
    cited_claim_ids: list[str]
    cited_policy_refs: list[str]
    guard_status: str
    status: str
    reviewed_by: UUID | None
    review_note: str | None


class AgentRunDetailOut(BaseModel):
    """Full run record with ordered steps and generated proposals."""

    id: UUID
    invoice_id: UUID
    evidence_epoch: int
    model_id: str
    status: str
    step_count: int
    cost_micro_usd: int
    error_code: str | None
    final_summary: str | None
    steps: list[AgentStepOut]
    proposals: list[AgentProposalOut]


class ReviewProposalRequest(BaseModel):
    """Explicit human review decision on a proposed agent recommendation."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    review_note: str | None = Field(default=None, max_length=500)


@router.post(
    "/invoices/{invoice_id}/investigate",
    response_model=InvestigationOut,
    status_code=201,
    dependencies=[Depends(require_csrf)],
)
async def investigate_invoice(
    invoice_id: UUID,
    request: Request,
    principal: AgentRunPrincipal,
    session: DbSession,
    request_id: RequestId,
    body: InvestigateRequest | None = None,
) -> InvestigationOut:
    """Run a read/propose-only investigation for an invoice (never mutates invoice status)."""
    params = body or InvestigateRequest()
    gateway = getattr(request.app.state, "agent_gateway", None)
    if gateway is None:
        gateway = build_default_offline_agent_gateway()
    res = await agent_svc.investigate_invoice(
        session,
        principal.org_id,
        invoice_id,
        gateway=gateway,
        model_id=OFFLINE_AGENT_MODEL_ID,
        budget_cap_micro_usd=params.budget_cap_micro_usd,
        max_steps=params.max_steps,
        created_by=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    return InvestigationOut(
        run_id=res.run_id,
        invoice_id=res.invoice_id,
        evidence_epoch=res.evidence_epoch,
        model_id=res.model_id,
        status=res.status,
        step_count=res.step_count,
        input_tokens=res.input_tokens,
        output_tokens=res.output_tokens,
        cost_micro_usd=res.cost_micro_usd,
        error_code=res.error_code,
        final_summary=res.final_summary,
        proposal_id=res.proposal_id,
        proposal_type=res.proposal_type,
        proposal_status=res.proposal_status,
        guard_status=res.guard_status,
        cited_claim_ids=list(res.cited_claim_ids),
        cited_policy_refs=list(res.cited_policy_refs),
    )


@router.get("/runs/{run_id}", response_model=AgentRunDetailOut)
async def get_run(
    run_id: UUID,
    _principal: AgentReadPrincipal,
    session: DbSession,
) -> AgentRunDetailOut:
    """Read an agent run with its append-only trace steps and proposals."""
    detail = await agent_svc.get_agent_run_detail(session, run_id)
    if detail is None:
        raise NotFoundError("Agent run not found.")
    run, steps, proposals = detail
    return AgentRunDetailOut(
        id=run.id,
        invoice_id=run.invoice_id,
        evidence_epoch=run.evidence_epoch,
        model_id=run.model_id,
        status=run.status,
        step_count=run.step_count,
        cost_micro_usd=run.cost_micro_usd,
        error_code=run.error_code,
        final_summary=run.final_summary,
        steps=[
            AgentStepOut(
                step_no=s.step_no,
                step_type=s.step_type,
                tool_name=s.tool_name,
                args_json=dict(s.args_json),
                output_json=dict(s.output_json),
                status=s.status,
                error_code=s.error_code,
                input_tokens=s.input_tokens,
                output_tokens=s.output_tokens,
                cost_micro_usd=s.cost_micro_usd,
                latency_ms=s.latency_ms,
            )
            for s in steps
        ],
        proposals=[
            AgentProposalOut(
                id=p.id,
                agent_run_id=p.agent_run_id,
                invoice_id=p.invoice_id,
                evidence_epoch=p.evidence_epoch,
                proposal_type=p.proposal_type,
                summary=p.summary,
                rationale=p.rationale,
                cited_claim_ids=list(p.cited_claim_ids),
                cited_policy_refs=list(p.cited_policy_refs),
                guard_status=p.guard_status,
                status=p.status,
                reviewed_by=p.reviewed_by,
                review_note=p.review_note,
            )
            for p in proposals
        ],
    )


@router.get("/invoices/{invoice_id}/proposals", response_model=list[AgentProposalOut])
async def list_proposals(
    invoice_id: UUID,
    _principal: AgentReadPrincipal,
    session: DbSession,
) -> list[AgentProposalOut]:
    """List agent proposals for an invoice."""
    rows = await agent_svc.list_invoice_proposals(session, invoice_id)
    return [
        AgentProposalOut(
            id=p.id,
            agent_run_id=p.agent_run_id,
            invoice_id=p.invoice_id,
            evidence_epoch=p.evidence_epoch,
            proposal_type=p.proposal_type,
            summary=p.summary,
            rationale=p.rationale,
            cited_claim_ids=list(p.cited_claim_ids),
            cited_policy_refs=list(p.cited_policy_refs),
            guard_status=p.guard_status,
            status=p.status,
            reviewed_by=p.reviewed_by,
            review_note=p.review_note,
        )
        for p in rows
    ]


@router.post(
    "/proposals/{proposal_id}/review",
    response_model=AgentProposalOut,
    dependencies=[Depends(require_csrf)],
)
async def review_agent_proposal(
    proposal_id: UUID,
    body: ReviewProposalRequest,
    principal: AgentReviewPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> AgentProposalOut:
    """Approve or reject a proposed recommendation (human sign-off only)."""
    prop = await agent_svc.review_proposal(
        session,
        principal.org_id,
        proposal_id,
        decision=body.decision,
        review_note=body.review_note,
        reviewer_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return AgentProposalOut(
        id=prop.id,
        agent_run_id=prop.agent_run_id,
        invoice_id=prop.invoice_id,
        evidence_epoch=prop.evidence_epoch,
        proposal_type=prop.proposal_type,
        summary=prop.summary,
        rationale=prop.rationale,
        cited_claim_ids=list(prop.cited_claim_ids),
        cited_policy_refs=list(prop.cited_policy_refs),
        guard_status=prop.guard_status,
        status=prop.status,
        reviewed_by=prop.reviewed_by,
        review_note=prop.review_note,
    )
