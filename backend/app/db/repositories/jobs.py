"""Persistence queries for the job queue (repositories never commit)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.jobs import Job

_CLAIM = text(
    "SELECT job_id, job_org_id, job_kind FROM public.claim_next_job("
    "CAST(:worker AS text), CAST(:lease AS integer), CAST(:kinds AS text[]))"
)

_FENCE = "WHERE id = :id AND state = 'running' AND locked_by = :worker AND attempts = :attempts"

_HEARTBEAT = text(
    "UPDATE public.jobs SET "
    "locked_until = now() + make_interval(secs => CAST(:lease AS double precision)), "
    "updated_at = now() " + _FENCE + " RETURNING id"
)

_COMPLETE = text(
    "UPDATE public.jobs SET state = 'done', locked_by = NULL, locked_until = NULL, "
    "last_error = NULL, updated_at = now() " + _FENCE + " RETURNING id"
)

_FAIL = text(
    "UPDATE public.jobs SET state = CAST(:state AS text), "
    "run_at = now() + make_interval(secs => CAST(:delay AS double precision)), "
    "locked_by = NULL, locked_until = NULL, last_error = :error, updated_at = now() "
    + _FENCE
    + " RETURNING id"
)


async def enqueue(
    session: AsyncSession,
    *,
    org_id: UUID,
    kind: str,
    payload: dict[str, Any],
    max_attempts: int,
    dedupe_key: str | None,
    run_at: datetime | None,
) -> tuple[UUID, bool]:
    """Insert a job in the caller's transaction; return (job_id, created).

    With a dedupe_key, an already queued or running job of the same kind in the
    same org is returned instead (created=False). The caller must have set the
    tenant context, because the insert is checked by row-level security.
    """
    values: dict[str, Any] = {
        "org_id": org_id,
        "kind": kind,
        "payload": payload,
        "max_attempts": max_attempts,
        "dedupe_key": dedupe_key,
    }
    if run_at is not None:
        values["run_at"] = run_at
    stmt = (
        pg_insert(Job)
        .values(**values)
        .on_conflict_do_nothing(
            index_elements=["org_id", "kind", "dedupe_key"],
            index_where=text("dedupe_key IS NOT NULL AND state IN ('queued', 'running')"),
        )
        .returning(Job.id)
    )
    new_id = (await session.execute(stmt)).scalar_one_or_none()
    if new_id is not None:
        return new_id, True
    existing = select(Job.id).where(
        Job.org_id == org_id,
        Job.kind == kind,
        Job.dedupe_key == dedupe_key,
        Job.state.in_(("queued", "running")),
    )
    return (await session.execute(existing)).scalar_one(), False


async def claim_next(
    session: AsyncSession,
    *,
    worker_id: str,
    lease_seconds: int,
    kinds: list[str],
) -> tuple[UUID, UUID, str] | None:
    """Claim the next due job across all orgs through the narrow definer function."""
    row = (
        await session.execute(
            _CLAIM,
            {"worker": worker_id, "lease": lease_seconds, "kinds": kinds},
        )
    ).first()
    if row is None:
        return None
    return row.job_id, row.job_org_id, row.job_kind


async def get_job(session: AsyncSession, job_id: UUID) -> Job | None:
    """Load a job inside the current tenant."""
    stmt = select(Job).where(Job.id == job_id).execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def extend_lease(
    session: AsyncSession,
    *,
    job_id: UUID,
    worker_id: str,
    attempts: int,
    lease_seconds: int,
) -> bool:
    """Extend the lease; False if this worker no longer owns the attempt."""
    result = await session.execute(
        _HEARTBEAT,
        {"id": job_id, "worker": worker_id, "attempts": attempts, "lease": float(lease_seconds)},
    )
    return result.first() is not None


async def mark_done(
    session: AsyncSession,
    *,
    job_id: UUID,
    worker_id: str,
    attempts: int,
) -> bool:
    """Mark the attempt done; False if this worker no longer owns it."""
    result = await session.execute(
        _COMPLETE,
        {"id": job_id, "worker": worker_id, "attempts": attempts},
    )
    return result.first() is not None


async def mark_failed(
    session: AsyncSession,
    *,
    job_id: UUID,
    worker_id: str,
    attempts: int,
    state: str,
    delay_seconds: float,
    error: str,
) -> bool:
    """Record a failed attempt (queued, dead, or failed); False if ownership was lost."""
    result = await session.execute(
        _FAIL,
        {
            "id": job_id,
            "worker": worker_id,
            "attempts": attempts,
            "state": state,
            "delay": delay_seconds,
            "error": error,
        },
    )
    return result.first() is not None
