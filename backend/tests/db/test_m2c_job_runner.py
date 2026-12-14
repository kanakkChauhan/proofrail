"""Real-commit tests for JobRunner, including crash recovery after a SIGKILL."""

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db.models.identity import Organization
from app.db.session import build_engine, build_session_factory, set_tenant_context
from app.domain.jobs import PermanentJobError
from app.services.jobs import ClaimedJob, EnqueueResult, JobHandler, JobRunner


@dataclass
class Env:
    admin: async_sessionmaker[AsyncSession]
    app: async_sessionmaker[AsyncSession]
    org_id: UUID
    kind: str


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    admin_engine = build_engine()
    app_engine = build_engine(get_settings().app_database_url.get_secret_value())
    admin = build_session_factory(admin_engine)
    app = build_session_factory(app_engine)
    async with admin() as session:
        org = Organization(name="Job Runner Org", slug=f"jobrun-{uuid4().hex[:8]}")
        session.add(org)
        await session.commit()
        org_id = org.id
    try:
        yield Env(admin=admin, app=app, org_id=org_id, kind=f"test.{uuid4().hex[:10]}")
    finally:
        async with admin() as session:
            await session.execute(text("DELETE FROM public.jobs WHERE org_id = :o"), {"o": org_id})
            await session.execute(
                text("DELETE FROM public.organizations WHERE id = :o"),
                {"o": org_id},
            )
            await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


def _runner(
    env: Env,
    handler: JobHandler | None = None,
    *,
    worker: str = "worker-1",
    **overrides: Any,
) -> JobRunner:
    values: dict[str, Any] = {"job_lease_seconds": 5, "job_heartbeat_seconds": 1.0, **overrides}
    runner = JobRunner(env.app, Settings(**values), worker, rng=lambda: 0.0)
    if handler is not None:
        runner.register(env.kind, handler)
    return runner


async def _enqueue(env: Env, runner: JobRunner, **kwargs: Any) -> EnqueueResult:
    async with env.app() as session:
        await set_tenant_context(session, env.org_id)
        result = await runner.enqueue(session, org_id=env.org_id, kind=env.kind, **kwargs)
        await session.commit()
    return result


async def _row(env: Env, job_id: UUID) -> Any:
    stmt = text(
        "SELECT state, attempts, locked_by, last_error, run_at > now() AS in_future, "
        "locked_until > now() AS lease_live FROM public.jobs WHERE id = :id"
    )
    async with env.admin() as session:
        return (await session.execute(stmt, {"id": job_id})).one()


async def _admin_exec(env: Env, sql: str, job_id: UUID) -> None:
    async with env.admin() as session:
        await session.execute(text(sql), {"id": job_id})
        await session.commit()


async def _expire_lease(env: Env, job_id: UUID) -> None:
    await _admin_exec(
        env,
        "UPDATE public.jobs SET locked_until = now() - interval '1 second' WHERE id = :id",
        job_id,
    )


async def _noop(job: ClaimedJob) -> None:
    return None


async def test_successful_job_is_marked_done(env: Env) -> None:
    seen: list[dict[str, Any]] = []

    async def handler(job: ClaimedJob) -> None:
        seen.append(job.payload)

    runner = _runner(env, handler)
    result = await _enqueue(env, runner, payload={"n": 1})
    assert result.created is True

    assert await runner.run_once() is True
    assert seen == [{"n": 1}]
    row = await _row(env, result.job_id)
    assert (row.state, row.attempts, row.locked_by) == ("done", 1, None)
    assert await runner.run_once() is False


async def test_enqueue_with_dedupe_key_returns_the_active_job(env: Env) -> None:
    runner = _runner(env, _noop)
    first = await _enqueue(env, runner, dedupe_key="doc-1")
    second = await _enqueue(env, runner, dedupe_key="doc-1")
    assert first.created is True
    assert second.created is False
    assert second.job_id == first.job_id


async def test_failure_retries_with_backoff_then_goes_dead(env: Env) -> None:
    async def boom(job: ClaimedJob) -> None:
        raise RuntimeError("do-not-store-this-text")

    runner = _runner(env, boom)
    result = await _enqueue(env, runner, max_attempts=2)

    assert await runner.run_once() is True
    row = await _row(env, result.job_id)
    assert (row.state, row.attempts, row.last_error) == ("queued", 1, "RuntimeError")
    assert row.in_future is True
    assert await runner.run_once() is False

    await _admin_exec(
        env,
        "UPDATE public.jobs SET run_at = now() - interval '1 second' WHERE id = :id",
        result.job_id,
    )
    assert await runner.run_once() is True
    row = await _row(env, result.job_id)
    assert (row.state, row.attempts) == ("dead", 2)


async def test_permanent_error_fails_immediately_with_its_message(env: Env) -> None:
    async def bad(job: ClaimedJob) -> None:
        raise PermanentJobError("unsupported file type")

    runner = _runner(env, bad)
    result = await _enqueue(env, runner)
    assert await runner.run_once() is True
    row = await _row(env, result.job_id)
    assert (row.state, row.attempts) == ("failed", 1)
    assert row.last_error == "PermanentJobError: unsupported file type"


async def test_kinds_without_a_handler_are_never_claimed(env: Env) -> None:
    runner = _runner(env, _noop)
    other = JobRunner(env.app, Settings(), "worker-other")
    other.register(f"other.{uuid4().hex[:8]}", _noop)
    result = await _enqueue(env, runner)

    assert await other.run_once() is False
    assert (await _row(env, result.job_id)).state == "queued"


async def test_heartbeat_keeps_the_lease_alive_past_its_length(env: Env) -> None:
    started = asyncio.Event()

    async def slow(job: ClaimedJob) -> None:
        started.set()
        await asyncio.sleep(3.0)

    runner = _runner(env, slow, job_lease_seconds=2, job_heartbeat_seconds=0.5)
    rival = _runner(env, slow, worker="worker-2", job_lease_seconds=2, job_heartbeat_seconds=0.5)
    result = await _enqueue(env, runner)

    task = asyncio.create_task(runner.run_once())
    await asyncio.wait_for(started.wait(), timeout=10)
    await asyncio.sleep(2.5)

    assert (await _row(env, result.job_id)).lease_live is True
    assert await rival.run_once() is False
    assert await task is True
    assert (await _row(env, result.job_id)).state == "done"


async def test_lost_lease_cancels_the_handler_and_writes_nothing(env: Env) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def stuck(job: ClaimedJob) -> None:
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    runner = _runner(env, stuck, job_lease_seconds=5, job_heartbeat_seconds=0.5)
    result = await _enqueue(env, runner)
    job = await runner.claim_one()
    assert job is not None

    task = asyncio.create_task(runner.process(job))
    await asyncio.wait_for(started.wait(), timeout=10)
    await _admin_exec(
        env,
        "UPDATE public.jobs SET locked_by = 'thief' WHERE id = :id",
        result.job_id,
    )

    assert await asyncio.wait_for(task, timeout=10) == "lease_lost"
    assert cancelled.is_set()
    row = await _row(env, result.job_id)
    assert (row.state, row.locked_by) == ("running", "thief")


async def test_stale_attempt_cannot_complete_a_reclaimed_job(env: Env) -> None:
    first = _runner(env, _noop, worker="w1")
    second = _runner(env, _noop, worker="w2")
    result = await _enqueue(env, first)

    job1 = await first.claim_one()
    assert job1 is not None and job1.attempts == 1
    await _expire_lease(env, result.job_id)
    job2 = await second.claim_one()
    assert job2 is not None and job2.attempts == 2

    assert await first.complete(job1) is False
    assert (await _row(env, result.job_id)).state == "running"
    assert await second.complete(job2) is True
    assert (await _row(env, result.job_id)).state == "done"


async def test_killed_worker_job_is_rerun_after_lease_expiry(env: Env) -> None:
    """Spec M2 acceptance: kill a worker mid-job; the job re-runs after the lease expires."""
    handled_attempts: list[int] = []

    async def handler(job: ClaimedJob) -> None:
        handled_attempts.append(job.attempts)

    rescuer = _runner(env, handler, worker="rescuer")
    result = await _enqueue(env, rescuer)

    backend_dir = Path(__file__).resolve().parents[2]
    helper = Path(__file__).with_name("worker_crash_helper.py")
    child_env = {
        **os.environ,
        "PYTHONPATH": str(backend_dir),
        "JOB_LEASE_SECONDS": "3",
        "JOB_HEARTBEAT_SECONDS": "1",
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(helper),
        env.kind,
        cwd=str(backend_dir),
        env=child_env,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert proc.stdout is not None
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=30)
        assert line.decode().startswith(f"CLAIMED {result.job_id}")
        row = await _row(env, result.job_id)
        assert (row.state, row.attempts) == ("running", 1)
        assert str(row.locked_by).startswith("crash-helper")
    finally:
        proc.kill()
        await proc.wait()

    claimed = None
    for _ in range(40):
        claimed = await rescuer.claim_one()
        if claimed is not None:
            break
        await asyncio.sleep(0.5)

    assert claimed is not None
    assert claimed.job_id == result.job_id
    assert claimed.attempts == 2
    assert await rescuer.process(claimed) == "done"
    assert handled_attempts == [2]
    assert (await _row(env, result.job_id)).state == "done"
