"""Job queue service: enqueue, claim, heartbeat, complete, fail, and the processing loop.

Invariants:
- Claiming is the only cross-org step; everything else runs under the job's tenant.
- Every write after the claim is fenced on (worker, attempt, state='running'), so a
  worker whose lease was taken over cannot overwrite the new owner's result.
- No network call or handler code runs inside an open database transaction.
- Job payloads and exception text are never logged or stored (class name only),
  except the deliberate message of PermanentJobError.
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.repositories import jobs as jobs_repo
from app.db.session import set_tenant_context
from app.domain.jobs import (
    FailureOutcome,
    PermanentJobError,
    failure_outcome,
    retry_delay_seconds,
)

logger = logging.getLogger(__name__)

ERROR_TEXT_MAX_LENGTH = 500
ProcessResult = Literal["done", "retry", "dead", "failed", "lease_lost"]
_STATE_BY_OUTCOME: dict[FailureOutcome, str] = {
    "retry": "queued",
    "dead": "dead",
    "failed": "failed",
}


@dataclass(frozen=True)
class ClaimedJob:
    """A job this worker currently holds a lease on."""

    job_id: UUID
    org_id: UUID
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int


@dataclass(frozen=True)
class EnqueueResult:
    """Outcome of enqueue: the job id, and whether a new job was created."""

    job_id: UUID
    created: bool


JobHandler = Callable[[ClaimedJob], Awaitable[None]]


def _safe_error_text(exc: BaseException) -> str:
    if isinstance(exc, PermanentJobError):
        return f"PermanentJobError: {exc}"[:ERROR_TEXT_MAX_LENGTH]
    return type(exc).__name__


class JobRunner:
    """Enqueue jobs and process them with leases, heartbeats, retries, and dead-lettering."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        worker_id: str,
        handlers: dict[str, JobHandler] | None = None,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._worker_id = worker_id
        self._handlers: dict[str, JobHandler] = dict(handlers) if handlers else {}
        self._rng = rng

    def register(self, kind: str, handler: JobHandler) -> None:
        """Register the handler for a job kind."""
        self._handlers[kind] = handler

    async def enqueue(
        self,
        session: AsyncSession,
        *,
        org_id: UUID,
        kind: str,
        payload: dict[str, Any] | None = None,
        max_attempts: int | None = None,
        dedupe_key: str | None = None,
        run_at: datetime | None = None,
    ) -> EnqueueResult:
        """Enqueue in the caller's open transaction; the caller sets tenant context and commits."""
        job_id, created = await jobs_repo.enqueue(
            session,
            org_id=org_id,
            kind=kind,
            payload=payload if payload is not None else {},
            max_attempts=(
                max_attempts if max_attempts is not None else self._settings.job_max_attempts
            ),
            dedupe_key=dedupe_key,
            run_at=run_at,
        )
        return EnqueueResult(job_id=job_id, created=created)

    async def claim_one(self) -> ClaimedJob | None:
        """Claim the next due job for a registered kind, or return None."""
        kinds = sorted(self._handlers)
        if not kinds:
            return None
        async with self._factory() as session:
            claimed = await jobs_repo.claim_next(
                session,
                worker_id=self._worker_id,
                lease_seconds=self._settings.job_lease_seconds,
                kinds=kinds,
            )
            await session.commit()
        if claimed is None:
            return None
        job_id, org_id, _kind = claimed
        async with self._factory() as session:
            await set_tenant_context(session, org_id)
            job = await jobs_repo.get_job(session, job_id)
            if job is None:
                return None
            return ClaimedJob(
                job_id=job.id,
                org_id=job.org_id,
                kind=job.kind,
                payload=dict(job.payload),
                attempts=job.attempts,
                max_attempts=job.max_attempts,
            )

    async def heartbeat(self, job: ClaimedJob) -> bool:
        """Extend the lease. False means this worker lost the job."""
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            ok = await jobs_repo.extend_lease(
                session,
                job_id=job.job_id,
                worker_id=self._worker_id,
                attempts=job.attempts,
                lease_seconds=self._settings.job_lease_seconds,
            )
            await session.commit()
        return ok

    async def complete(self, job: ClaimedJob) -> bool:
        """Mark the job done. False means this worker lost the job."""
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            ok = await jobs_repo.mark_done(
                session,
                job_id=job.job_id,
                worker_id=self._worker_id,
                attempts=job.attempts,
            )
            await session.commit()
        return ok

    async def fail(self, job: ClaimedJob, exc: BaseException) -> ProcessResult:
        """Record a failed attempt: retry with backoff, dead-letter, or fail permanently."""
        outcome = failure_outcome(
            job.attempts,
            job.max_attempts,
            retryable=not isinstance(exc, PermanentJobError),
        )
        delay = retry_delay_seconds(job.attempts, jitter=self._rng()) if outcome == "retry" else 0.0
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            ok = await jobs_repo.mark_failed(
                session,
                job_id=job.job_id,
                worker_id=self._worker_id,
                attempts=job.attempts,
                state=_STATE_BY_OUTCOME[outcome],
                delay_seconds=delay,
                error=_safe_error_text(exc),
            )
            await session.commit()
        return outcome if ok else "lease_lost"

    async def process(self, job: ClaimedJob) -> ProcessResult:
        """Run the handler with a heartbeat. Writes nothing if the lease is lost."""
        handler = self._handlers.get(job.kind)
        if handler is None:
            return await self.fail(job, PermanentJobError("no handler registered for kind"))

        work = asyncio.ensure_future(handler(job))
        beat = asyncio.ensure_future(self._heartbeat_loop(job))
        try:
            await asyncio.wait({work, beat}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                logger.warning(
                    "lease lost or heartbeat failed job=%s kind=%s",
                    job.job_id,
                    job.kind,
                )
                return "lease_lost"
            beat.cancel()
            exc: BaseException | None = (
                RuntimeError("handler cancelled") if work.cancelled() else work.exception()
            )
            if exc is None:
                if await self.complete(job):
                    return "done"
                return "lease_lost"
            result = await self.fail(job, exc)
            logger.warning(
                "job failed job=%s kind=%s attempt=%s outcome=%s error=%s",
                job.job_id,
                job.kind,
                job.attempts,
                result,
                type(exc).__name__,
            )
            return result
        finally:
            for task in (work, beat):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, beat, return_exceptions=True)

    async def run_once(self) -> bool:
        """Claim and process at most one job. True if a job was handled."""
        job = await self.claim_one()
        if job is None:
            return False
        await self.process(job)
        return True

    async def run_forever(self, stop: asyncio.Event) -> None:
        """Process jobs until `stop` is set, finishing the current job first."""
        poll = self._settings.job_poll_interval_seconds
        while not stop.is_set():
            try:
                handled = await self.run_once()
            except Exception:
                logger.exception("worker iteration failed")
                handled = False
            if handled:
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll)
            except TimeoutError:
                pass

    async def _heartbeat_loop(self, job: ClaimedJob) -> None:
        interval = self._settings.job_heartbeat_seconds
        while True:
            await asyncio.sleep(interval)
            if not await self.heartbeat(job):
                return
