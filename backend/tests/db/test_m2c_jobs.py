"""DB tests for the jobs table and the narrow claim_next_job function."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.identity import Organization
from app.db.models.jobs import Job
from app.db.session import set_tenant_context

CLAIM_SQL = text(
    "SELECT job_id, job_org_id, job_kind FROM public.claim_next_job("
    "CAST(:w AS text), CAST(:l AS integer), CAST(:k AS text[]))"
)


async def _org(db: AsyncSession) -> Organization:
    org = Organization(name="Jobs Test Org", slug=f"jobs-{uuid4().hex[:8]}")
    db.add(org)
    await db.flush()
    return org


def _kind() -> str:
    return f"test.{uuid4().hex[:10]}"


async def _claim(db: AsyncSession, kind: str, *, worker: str = "worker-1", lease: int = 60) -> Any:
    await db.execute(text("SET LOCAL ROLE proofrail_app"))
    row = (await db.execute(CLAIM_SQL, {"w": worker, "l": lease, "k": [kind]})).first()
    await db.execute(text("RESET ROLE"))
    return row


async def _state(db: AsyncSession, job_id: UUID) -> Any:
    stmt = text(
        "SELECT state, attempts, locked_by, last_error, locked_until > now() AS lease_live "
        "FROM public.jobs WHERE id = :id"
    )
    return (await db.execute(stmt, {"id": job_id})).one()


async def _expire_lease(db: AsyncSession, job_id: UUID) -> None:
    await db.execute(
        text("UPDATE public.jobs SET locked_until = now() - interval '1 second' WHERE id = :id"),
        {"id": job_id},
    )


async def test_claim_marks_job_running_with_a_live_lease(db_session: AsyncSession) -> None:
    org, kind = await _org(db_session), _kind()
    job = Job(org_id=org.id, kind=kind)
    db_session.add(job)
    await db_session.flush()

    row = await _claim(db_session, kind)
    assert row is not None
    assert (row.job_id, row.job_org_id, row.job_kind) == (job.id, org.id, kind)

    state = await _state(db_session, job.id)
    assert state.state == "running"
    assert state.attempts == 1
    assert state.locked_by == "worker-1"
    assert state.lease_live is True

    assert await _claim(db_session, kind) is None


async def test_future_run_at_is_not_claimed(db_session: AsyncSession) -> None:
    org, kind = await _org(db_session), _kind()
    db_session.add(Job(org_id=org.id, kind=kind, run_at=datetime.now(UTC) + timedelta(hours=1)))
    await db_session.flush()
    assert await _claim(db_session, kind) is None


async def test_kind_filter_only_claims_matching_kinds(db_session: AsyncSession) -> None:
    org = await _org(db_session)
    kind, other = _kind(), _kind()
    db_session.add(Job(org_id=org.id, kind=kind))
    await db_session.flush()
    assert await _claim(db_session, other) is None
    assert await _claim(db_session, kind) is not None


async def test_two_claims_return_two_different_jobs(db_session: AsyncSession) -> None:
    org, kind = await _org(db_session), _kind()
    db_session.add_all([Job(org_id=org.id, kind=kind), Job(org_id=org.id, kind=kind)])
    await db_session.flush()
    first = await _claim(db_session, kind, worker="w1")
    second = await _claim(db_session, kind, worker="w2")
    assert first is not None and second is not None
    assert first.job_id != second.job_id
    assert await _claim(db_session, kind) is None


async def test_expired_lease_is_reclaimed_and_counts_an_attempt(db_session: AsyncSession) -> None:
    org, kind = await _org(db_session), _kind()
    job = Job(org_id=org.id, kind=kind)
    db_session.add(job)
    await db_session.flush()

    first = await _claim(db_session, kind, worker="crashed-worker")
    assert first is not None
    await _expire_lease(db_session, job.id)

    again = await _claim(db_session, kind, worker="rescuer")
    assert again is not None and again.job_id == job.id
    state = await _state(db_session, job.id)
    assert (state.state, state.attempts, state.locked_by) == ("running", 2, "rescuer")


async def test_expired_lease_with_no_attempts_left_goes_dead(db_session: AsyncSession) -> None:
    org, kind = await _org(db_session), _kind()
    job = Job(org_id=org.id, kind=kind, max_attempts=1)
    db_session.add(job)
    await db_session.flush()

    assert await _claim(db_session, kind) is not None
    await _expire_lease(db_session, job.id)
    assert await _claim(db_session, kind) is None

    state = await _state(db_session, job.id)
    assert state.state == "dead"
    assert state.locked_by is None
    assert state.last_error is not None


async def test_dedupe_key_is_unique_only_while_active(db_session: AsyncSession) -> None:
    org, kind = await _org(db_session), _kind()
    first = Job(org_id=org.id, kind=kind, dedupe_key="doc-1")
    db_session.add(first)
    await db_session.flush()

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(Job(org_id=org.id, kind=kind, dedupe_key="doc-1"))
            await db_session.flush()

    await db_session.execute(
        text("UPDATE public.jobs SET state = 'done' WHERE id = :id"),
        {"id": first.id},
    )
    db_session.add(Job(org_id=org.id, kind=kind, dedupe_key="doc-1"))
    await db_session.flush()


async def test_rls_isolates_jobs_between_tenants(db_session: AsyncSession) -> None:
    org_a, org_b, kind = await _org(db_session), await _org(db_session), _kind()
    job_a = Job(org_id=org_a.id, kind=kind)
    job_b = Job(org_id=org_b.id, kind=kind)
    db_session.add_all([job_a, job_b])
    await db_session.flush()

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    count_sql = text("SELECT id FROM public.jobs WHERE kind = :k")

    unset = (await db_session.execute(count_sql, {"k": kind})).scalars().all()
    assert unset == []

    await set_tenant_context(db_session, org_a.id)
    visible_a = (await db_session.execute(count_sql, {"k": kind})).scalars().all()
    assert visible_a == [job_a.id]

    await set_tenant_context(db_session, org_b.id)
    visible_b = (await db_session.execute(count_sql, {"k": kind})).scalars().all()
    assert visible_b == [job_b.id]


async def test_claim_function_is_a_pinned_definer_available_only_to_the_app_role(
    db_session: AsyncSession,
) -> None:
    row = (
        await db_session.execute(
            text("SELECT prosecdef, proconfig FROM pg_proc WHERE proname = 'claim_next_job'")
        )
    ).one()
    assert row.prosecdef is True
    assert any(c.startswith("search_path=") and "pg_catalog" in c for c in row.proconfig)

    grants = (
        await db_session.execute(
            text(
                "SELECT count(*) FILTER (WHERE a.grantee = 0) AS to_public, "
                "count(*) FILTER (WHERE a.grantee = "
                "(SELECT oid FROM pg_roles WHERE rolname = 'proofrail_app')) AS to_app "
                "FROM pg_proc p, aclexplode(p.proacl) AS a "
                "WHERE p.proname = 'claim_next_job'"
            )
        )
    ).one()
    assert grants.to_public == 0
    assert grants.to_app == 1
