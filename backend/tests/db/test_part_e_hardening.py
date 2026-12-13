"""PostgreSQL hardening tests for M1 Part E (proofrail_app audit RLS & policy check)."""

from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event, verify_audit_chain
from app.db.models import AuditEvent, Organization
from app.db.session import set_tenant_context


async def _create_org(session: AsyncSession, prefix: str) -> Organization:
    org = Organization(name=f"Synthetic {prefix}", slug=f"{prefix}-{uuid4().hex[:8]}")
    session.add(org)
    await session.flush()
    return org


async def test_audit_append_and_verify_under_proofrail_app(
    db_session: AsyncSession,
) -> None:
    """append_audit_event and verify_audit_chain work under proofrail_app + tenant context.

    Also proves proofrail_app cannot insert an audit event for another org.
    """
    org_a = await _create_org(db_session, "hard-a")
    org_b = await _create_org(db_session, "hard-b")

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, org_a.id)

    ev1 = await append_audit_event(
        db_session,
        org_id=org_a.id,
        event_type="org.initialized",
        actor_ref="system",
        subject_type="organization",
        subject_id=org_a.id,
        payload={"step": 1},
        request_id="req-hard-1",
    )
    await append_audit_event(
        db_session,
        org_id=org_a.id,
        event_type="vendor.created",
        actor_ref="user:clerk-1",
        subject_type="organization",
        subject_id=org_a.id,
        payload={"step": 2},
        request_id="req-hard-2",
        caused_by_event_id=ev1.id,
    )

    verification = await verify_audit_chain(db_session, org_a.id)
    assert verification.valid is True
    assert verification.checked_count == 2
    assert verification.failed_seq is None

    with pytest.raises(DBAPIError) as exc_info:
        async with db_session.begin_nested():
            await append_audit_event(
                db_session,
                org_id=org_b.id,
                event_type="cross_tenant.attempt",
                actor_ref="user:clerk-1",
                subject_type="organization",
                subject_id=org_b.id,
                payload={"blocked": True},
                request_id="req-hard-cross",
            )
    assert "row-level security" in str(exc_info.value).lower()


async def test_proofrail_app_cannot_read_other_org_audit_events(
    db_session: AsyncSession,
) -> None:
    """Under proofrail_app, audit_events reads return only the active tenant's rows."""
    org_a = await _create_org(db_session, "read-a")
    org_b = await _create_org(db_session, "read-b")

    ev_a = await append_audit_event(
        db_session,
        org_id=org_a.id,
        event_type="org.initialized",
        actor_ref="system",
        subject_type="organization",
        subject_id=org_a.id,
        payload={"tenant": "a"},
        request_id="req-read-a",
    )
    await append_audit_event(
        db_session,
        org_id=org_b.id,
        event_type="org.initialized",
        actor_ref="system",
        subject_type="organization",
        subject_id=org_b.id,
        payload={"tenant": "b"},
        request_id="req-read-b",
    )

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, org_a.id)

    visible = (await db_session.execute(select(AuditEvent))).scalars().all()
    assert [row.id for row in visible] == [ev_a.id]

    other_rows = (
        (
            await db_session.execute(
                select(AuditEvent).where(AuditEvent.org_id == org_b.id),
            )
        )
        .scalars()
        .all()
    )
    assert other_rows == []

    other_check = await verify_audit_chain(db_session, org_b.id)
    assert other_check.valid is True
    assert other_check.checked_count == 0


async def test_all_org_id_tables_have_tenant_isolation_policy(
    db_session: AsyncSession,
) -> None:
    """Every base table in public with an org_id column has a tenant_isolation policy."""
    stmt = text(
        """
        SELECT c.table_name, p.policyname
        FROM information_schema.columns AS c
        JOIN pg_namespace AS pn
          ON pn.nspname = c.table_schema
        JOIN pg_class AS pc
          ON pc.relnamespace = pn.oid AND pc.relname = c.table_name
        LEFT JOIN pg_policies AS p
          ON p.schemaname = c.table_schema
         AND p.tablename = c.table_name
         AND p.policyname = 'tenant_isolation'
        WHERE c.table_schema = 'public'
          AND c.column_name = 'org_id'
          AND pc.relkind = 'r'
        ORDER BY c.table_name
        """
    )
    rows = (await db_session.execute(stmt)).all()
    assert len(rows) >= 23

    missing_policy = [table_name for table_name, policy in rows if policy is None]
    assert missing_policy == [], f"Tables missing tenant_isolation policy: {missing_policy}"
