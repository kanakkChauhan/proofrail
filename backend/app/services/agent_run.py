"""Agent investigation service with phase-committed transactions and human review (M7, D-019)."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.loop import ZERO_MODEL_PRICE, AgentLoopOutcome, StepRecord, run_agent_loop
from app.agent.tools import execute_read_tool_query
from app.ai.gateway import ModelGateway
from app.db.audit import append_audit_event
from app.db.models.agent import AgentProposal, AgentRun, AgentStep
from app.db.models.transactions import Invoice
from app.db.session import set_tenant_context
from app.domain.ai import ModelPrice
from app.domain.errors import NotFoundError, ValidationError

AGENT_RUN_COMPLETED_EVENT = "agent.run_completed"
AGENT_RUN_FAILED_EVENT = "agent.run_failed"
AGENT_PROPOSAL_REVIEWED_EVENT = "agent.proposal_reviewed"


@dataclass(frozen=True)
class InvestigationResult:
    """Persisted outcome returned after an agent investigation finishes."""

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
    cited_claim_ids: tuple[str, ...]
    cited_policy_refs: tuple[str, ...]


class _SessionAgentStore:
    """Commits after every read tool and step so no DB tx spans a model call."""

    def __init__(self, session: AsyncSession, *, org_id: UUID, invoice_id: UUID, run_id: UUID):
        self._session = session
        self._org_id = org_id
        self._invoice_id = invoice_id
        self._run_id = run_id

    async def execute_read_tool(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        await set_tenant_context(self._session, self._org_id)
        out = await execute_read_tool_query(
            self._session,
            invoice_id=self._invoice_id,
            tool_name=tool_name,
            args=args,
        )
        await self._session.commit()
        return out

    async def record_step(self, step: StepRecord) -> None:
        await set_tenant_context(self._session, self._org_id)
        self._session.add(
            AgentStep(
                org_id=self._org_id,
                agent_run_id=self._run_id,
                step_no=step.step_no,
                step_type=step.step_type,
                tool_name=step.tool_name,
                args_json=step.args_json,
                output_json=step.output_json,
                status=step.status,
                error_code=step.error_code,
                input_tokens=step.input_tokens,
                output_tokens=step.output_tokens,
                cost_micro_usd=step.cost_micro_usd,
                latency_ms=step.latency_ms,
            )
        )
        run = await self._session.get(AgentRun, self._run_id)
        if run is not None:
            run.step_count = step.step_no
            run.input_tokens += step.input_tokens
            run.output_tokens += step.output_tokens
            run.cost_micro_usd += step.cost_micro_usd
        await self._session.commit()


async def investigate_invoice(
    session: AsyncSession,
    org_id: UUID,
    invoice_id: UUID,
    *,
    gateway: ModelGateway,
    model_id: str = "fake-offline-agent-v1",
    price: ModelPrice = ZERO_MODEL_PRICE,
    budget_cap_micro_usd: int = 100_000,
    max_steps: int = 6,
    created_by: UUID | None = None,
    actor_ref: str = "system:agent",
    request_id: str = "agent:investigate",
) -> InvestigationResult:
    """Run a read/propose-only investigation, committing between DB and model phases."""
    if not (1 <= max_steps <= 20):
        raise ValidationError(
            "max_steps must be between 1 and 20.",
            details={"reason": "invalid_max_steps"},
        )

    await set_tenant_context(session, org_id)
    inv_row = (
        await session.execute(
            select(Invoice.id, Invoice.evidence_epoch).where(Invoice.id == invoice_id)
        )
    ).first()
    if inv_row is None:
        raise NotFoundError("Invoice not found.")
    epoch = int(inv_row.evidence_epoch)

    run = AgentRun(
        org_id=org_id,
        invoice_id=invoice_id,
        evidence_epoch=epoch,
        model_id=model_id,
        status="running",
        max_steps=max_steps,
        budget_cap_micro_usd=budget_cap_micro_usd,
        created_by=created_by,
    )
    session.add(run)
    await session.flush()
    run_id = run.id
    # Close DB transaction before entering model-call loop (gateway invariant).
    await session.commit()

    store = _SessionAgentStore(session, org_id=org_id, invoice_id=invoice_id, run_id=run_id)
    outcome: AgentLoopOutcome = await run_agent_loop(
        invoice_id=str(invoice_id),
        evidence_epoch=epoch,
        gateway=gateway,
        store=store,
        model_id=model_id,
        price=price,
        budget_cap_micro_usd=budget_cap_micro_usd,
        max_steps=max_steps,
    )

    await set_tenant_context(session, org_id)
    now = datetime.now(UTC)
    proposal_id: UUID | None = None
    proposal_type: str | None = None
    proposal_status: str | None = None
    guard_status: str | None = None
    cited_claim_ids: tuple[str, ...] = ()
    cited_policy_refs: tuple[str, ...] = ()

    if outcome.proposal is not None and outcome.citation_check is not None:
        prop_status = "proposed" if outcome.citation_check.grounded else "blocked_ungrounded"
        proposal_row = AgentProposal(
            org_id=org_id,
            agent_run_id=run_id,
            invoice_id=invoice_id,
            evidence_epoch=epoch,
            proposal_type=outcome.proposal.proposal_type,
            summary=outcome.proposal.summary,
            rationale=outcome.proposal.rationale,
            payload_json=outcome.proposal.payload_json,
            cited_claim_ids=list(outcome.proposal.cited_claim_ids),
            cited_policy_refs=list(outcome.proposal.cited_policy_refs),
            guard_status=outcome.citation_check.guard_status,
            status=prop_status,
        )
        session.add(proposal_row)
        await session.flush()
        proposal_id = proposal_row.id
        proposal_type = proposal_row.proposal_type
        proposal_status = proposal_row.status
        guard_status = proposal_row.guard_status
        cited_claim_ids = outcome.proposal.cited_claim_ids
        cited_policy_refs = outcome.proposal.cited_policy_refs

    run_row = await session.get(AgentRun, run_id)
    if run_row is not None:
        run_row.status = outcome.status
        run_row.step_count = outcome.step_count
        run_row.input_tokens = outcome.input_tokens
        run_row.output_tokens = outcome.output_tokens
        run_row.cost_micro_usd = outcome.cost_micro_usd
        run_row.error_code = outcome.error_code
        run_row.final_summary = outcome.final_summary
        run_row.finished_at = now

    event_type = (
        AGENT_RUN_COMPLETED_EVENT if outcome.status == "completed" else AGENT_RUN_FAILED_EVENT
    )
    await append_audit_event(
        session,
        org_id=org_id,
        event_type=event_type,
        actor_ref=actor_ref,
        subject_type="invoice",
        subject_id=invoice_id,
        payload={
            "agent_run_id": str(run_id),
            "invoice_id": str(invoice_id),
            "evidence_epoch": epoch,
            "status": outcome.status,
            "step_count": outcome.step_count,
            "cost_micro_usd": outcome.cost_micro_usd,
            "error_code": outcome.error_code,
            "proposal_id": str(proposal_id) if proposal_id else None,
            "proposal_status": proposal_status,
            "guard_status": guard_status,
        },
        request_id=request_id,
        created_at=now,
    )
    await session.commit()

    return InvestigationResult(
        run_id=run_id,
        invoice_id=invoice_id,
        evidence_epoch=epoch,
        model_id=model_id,
        status=outcome.status,
        step_count=outcome.step_count,
        input_tokens=outcome.input_tokens,
        output_tokens=outcome.output_tokens,
        cost_micro_usd=outcome.cost_micro_usd,
        error_code=outcome.error_code,
        final_summary=outcome.final_summary,
        proposal_id=proposal_id,
        proposal_type=proposal_type,
        proposal_status=proposal_status,
        guard_status=guard_status,
        cited_claim_ids=cited_claim_ids,
        cited_policy_refs=cited_policy_refs,
    )


async def get_agent_run_detail(
    session: AsyncSession,
    run_id: UUID,
) -> tuple[AgentRun, list[AgentStep], list[AgentProposal]] | None:
    """Return an agent run with its ordered steps and proposals (RLS enforced)."""
    run = await session.get(AgentRun, run_id)
    if run is None:
        return None
    steps = list(
        (
            await session.execute(
                select(AgentStep)
                .where(AgentStep.agent_run_id == run_id)
                .order_by(AgentStep.step_no.asc())
            )
        )
        .scalars()
        .all()
    )
    proposals = list(
        (
            await session.execute(
                select(AgentProposal)
                .where(AgentProposal.agent_run_id == run_id)
                .order_by(AgentProposal.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    return run, steps, proposals


async def list_invoice_proposals(
    session: AsyncSession,
    invoice_id: UUID,
) -> list[AgentProposal]:
    """List agent proposals for an invoice in the current tenant."""
    return list(
        (
            await session.execute(
                select(AgentProposal)
                .where(AgentProposal.invoice_id == invoice_id)
                .order_by(AgentProposal.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def review_proposal(
    session: AsyncSession,
    org_id: UUID,
    proposal_id: UUID,
    *,
    decision: str,
    review_note: str | None,
    reviewer_id: UUID,
    actor_ref: str,
    request_id: str,
) -> AgentProposal:
    """Record explicit human approve/reject on a proposed recommendation.

    Never mutates invoice workflow status: advancing requires deterministic guard/match routes.
    Fails closed if the proposal is not `proposed` or if `evidence_epoch` has moved on.
    """
    if decision not in ("approve", "reject"):
        raise ValidationError(
            "decision must be 'approve' or 'reject'.",
            details={"reason": "invalid_review_decision"},
        )

    await set_tenant_context(session, org_id)
    proposal = (
        await session.execute(
            select(AgentProposal).where(AgentProposal.id == proposal_id).with_for_update()
        )
    ).scalar_one_or_none()
    if proposal is None:
        raise NotFoundError("Agent proposal not found.")
    if proposal.status != "proposed":
        raise ValidationError(
            "Only proposed recommendations can be reviewed.",
            details={"reason": "proposal_not_reviewable", "status": proposal.status},
        )

    current_epoch = (
        await session.execute(
            select(Invoice.evidence_epoch).where(Invoice.id == proposal.invoice_id)
        )
    ).scalar_one_or_none()
    if current_epoch is None or int(current_epoch) != int(proposal.evidence_epoch):
        raise ValidationError(
            "Proposal belongs to a stale evidence_epoch and cannot be approved.",
            details={"reason": "stale_evidence_epoch"},
        )

    now = datetime.now(UTC)
    proposal.status = "approved" if decision == "approve" else "rejected"
    proposal.reviewed_by = reviewer_id
    proposal.reviewed_at = now
    proposal.review_note = review_note.strip() if review_note and review_note.strip() else None

    await append_audit_event(
        session,
        org_id=org_id,
        event_type=AGENT_PROPOSAL_REVIEWED_EVENT,
        actor_ref=actor_ref,
        subject_type="invoice",
        subject_id=proposal.invoice_id,
        payload={
            "proposal_id": str(proposal.id),
            "agent_run_id": str(proposal.agent_run_id),
            "evidence_epoch": int(proposal.evidence_epoch),
            "decision": decision,
            "new_status": proposal.status,
            "note": proposal.review_note,
        },
        request_id=request_id,
        created_at=now,
    )
    await session.flush()
    return proposal
