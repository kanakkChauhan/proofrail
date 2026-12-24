"""Live tenant observability summary and audit timeline routes (M8, D-020)."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import DbSession, require_csrf, require_permission
from app.config import get_settings
from app.db.audit import verify_audit_chain
from app.db.repositories import jobs as jobs_repo
from app.domain.auth import Principal
from app.observability import RequestMetrics
from app.workers.jobs.maintenance import (
    LEDGER_SEAL_PACK_JOB_KIND,
    PAYMENT_RECONCILE_JOB_KIND,
)

router = APIRouter(prefix="/ops", tags=["ops"])

OpsReadPrincipal = Annotated[Principal, Depends(require_permission("invoice.read"))]
AuditReadPrincipal = Annotated[Principal, Depends(require_permission("audit.read"))]
JobsEnqueuePrincipal = Annotated[Principal, Depends(require_permission("jobs.enqueue"))]


class HttpMetricsOut(BaseModel):
    """In-process HTTP latency and status telemetry."""

    total_requests: int
    error_5xx_count: int
    by_status_class: dict[str, int]
    avg_latency_ms: float
    p95_latency_ms: float
    max_latency_ms: float


class OpsSummaryOut(BaseModel):
    """Tenant-scoped operational health, AI spend, and audit integrity summary."""

    org_id: UUID
    invoices_by_status: dict[str, int]
    agent_runs_by_status: dict[str, int]
    agent_proposals_by_status: dict[str, int]
    active_policy_count: int
    total_ai_cost_micro_usd: int
    audit_event_count: int
    audit_chain_valid: bool
    http_metrics: HttpMetricsOut


class AuditEventOut(BaseModel):
    """One append-only audit log event."""

    seq: int
    event_type: str
    actor_ref: str
    subject_type: str
    subject_id: UUID | None
    payload: dict[str, Any]
    request_id: str
    created_at: datetime


_INVOICE_STATUS_COUNTS = text("SELECT status, count(*) AS cnt FROM public.invoices GROUP BY status")
_AGENT_RUN_COUNTS = text("SELECT status, count(*) AS cnt FROM public.agent_runs GROUP BY status")
_AGENT_PROPOSAL_COUNTS = text(
    "SELECT status, count(*) AS cnt FROM public.agent_proposals GROUP BY status"
)
_ACTIVE_POLICY_COUNT = text("SELECT count(*) FROM public.policy_documents WHERE status = 'active'")
_AI_COST_TOTAL = text(
    """
    SELECT
        COALESCE((SELECT SUM(cost_micro_usd) FROM public.extraction_runs), 0)
        + COALESCE((SELECT SUM(cost_micro_usd) FROM public.agent_runs), 0)
    """
)
_AUDIT_COUNT = text("SELECT count(*) FROM public.audit_events")
_AUDIT_RECENT = text(
    """
    SELECT seq, event_type, actor_ref, subject_type, subject_id,
           payload, request_id, created_at
    FROM public.audit_events
    WHERE (CAST(:subject_id AS uuid) IS NULL OR subject_id = CAST(:subject_id AS uuid))
    ORDER BY seq DESC
    LIMIT CAST(:limit AS integer)
    """
)


@router.get("/summary", response_model=OpsSummaryOut)
async def ops_summary(
    request: Request,
    principal: OpsReadPrincipal,
    session: DbSession,
) -> OpsSummaryOut:
    """Return tenant-scoped operational counts, AI spend, audit chain health, and HTTP metrics."""
    inv_rows = (await session.execute(_INVOICE_STATUS_COUNTS)).all()
    run_rows = (await session.execute(_AGENT_RUN_COUNTS)).all()
    prop_rows = (await session.execute(_AGENT_PROPOSAL_COUNTS)).all()
    active_policies = int((await session.execute(_ACTIVE_POLICY_COUNT)).scalar_one())
    total_cost = int((await session.execute(_AI_COST_TOTAL)).scalar_one())
    audit_count = int((await session.execute(_AUDIT_COUNT)).scalar_one())
    chain = await verify_audit_chain(session, principal.org_id)
    await session.commit()

    metrics_obj = getattr(request.app.state, "metrics", None)
    snap = (
        metrics_obj.snapshot()
        if isinstance(metrics_obj, RequestMetrics)
        else RequestMetrics().snapshot()
    )
    return OpsSummaryOut(
        org_id=principal.org_id,
        invoices_by_status={str(r.status): int(r.cnt) for r in inv_rows},
        agent_runs_by_status={str(r.status): int(r.cnt) for r in run_rows},
        agent_proposals_by_status={str(r.status): int(r.cnt) for r in prop_rows},
        active_policy_count=active_policies,
        total_ai_cost_micro_usd=total_cost,
        audit_event_count=audit_count,
        audit_chain_valid=chain.valid,
        http_metrics=HttpMetricsOut(
            total_requests=snap.total_requests,
            error_5xx_count=snap.error_5xx_count,
            by_status_class=snap.by_status_class,
            avg_latency_ms=snap.avg_latency_ms,
            p95_latency_ms=snap.p95_latency_ms,
            max_latency_ms=snap.max_latency_ms,
        ),
    )


@router.get("/audit", response_model=list[AuditEventOut])
async def list_audit_events(
    _principal: AuditReadPrincipal,
    session: DbSession,
    subject_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> list[AuditEventOut]:
    """List recent append-only audit events for the tenant or one subject."""
    rows = (
        await session.execute(
            _AUDIT_RECENT,
            {"subject_id": subject_id, "limit": limit},
        )
    ).all()
    await session.commit()
    return [
        AuditEventOut(
            seq=int(r.seq),
            event_type=str(r.event_type),
            actor_ref=str(r.actor_ref),
            subject_type=str(r.subject_type),
            subject_id=r.subject_id,
            payload=dict(r.payload) if isinstance(r.payload, dict) else {},
            request_id=str(r.request_id),
            created_at=r.created_at,
        )
        for r in rows
    ]


class EnqueuedJobOut(BaseModel):
    """Summary of one background job enqueued into public.jobs."""

    job_id: UUID
    kind: str
    created: bool


@router.post(
    "/jobs/reconcile-payments",
    response_model=EnqueuedJobOut,
    dependencies=[Depends(require_csrf)],
)
async def enqueue_reconcile_payments_job(
    principal: JobsEnqueuePrincipal,
    session: DbSession,
) -> EnqueuedJobOut:
    """Enqueue a background stale-payment reconciliation job for the tenant."""
    settings = get_settings()
    job_id, created = await jobs_repo.enqueue(
        session,
        org_id=principal.org_id,
        kind=PAYMENT_RECONCILE_JOB_KIND,
        payload={"timeout_seconds": settings.payment_reconcile_timeout_seconds},
        max_attempts=settings.job_max_attempts,
        dedupe_key=None,
        run_at=None,
    )
    await session.commit()
    return EnqueuedJobOut(job_id=job_id, kind=PAYMENT_RECONCILE_JOB_KIND, created=created)


@router.post(
    "/jobs/seal-evidence-pack/{invoice_id}",
    response_model=EnqueuedJobOut,
    dependencies=[Depends(require_csrf)],
)
async def enqueue_seal_evidence_pack_job(
    invoice_id: UUID,
    principal: JobsEnqueuePrincipal,
    session: DbSession,
) -> EnqueuedJobOut:
    """Enqueue a background evidence-pack sealing job for an invoice."""
    settings = get_settings()
    job_id, created = await jobs_repo.enqueue(
        session,
        org_id=principal.org_id,
        kind=LEDGER_SEAL_PACK_JOB_KIND,
        payload={"invoice_id": str(invoice_id), "actor_user_id": str(principal.user_id)},
        max_attempts=settings.job_max_attempts,
        dedupe_key=None,
        run_at=None,
    )
    await session.commit()
    return EnqueuedJobOut(job_id=job_id, kind=LEDGER_SEAL_PACK_JOB_KIND, created=created)
