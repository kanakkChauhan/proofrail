"""M4 schema guarantees, checked from the catalog (no data needed)."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.parametrize("table", ["evidence", "claims"])
async def test_tables_have_forced_rls_and_a_policy(db_session: AsyncSession, table: str) -> None:
    row = (
        await db_session.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity, "
                "(SELECT count(*) FROM pg_policies p WHERE p.tablename = c.relname) "
                "FROM pg_class c WHERE c.relname = :t AND c.relkind = 'r'"
            ),
            {"t": table},
        )
    ).one()
    assert row[0] is True and row[1] is True and row[2] >= 1


async def test_a_claim_cannot_exist_without_evidence(db_session: AsyncSession) -> None:
    nullable = (
        await db_session.execute(
            text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = 'claims' AND column_name = 'evidence_id'"
            )
        )
    ).scalar_one()
    assert nullable == "NO"


async def test_the_app_role_can_append_evidence_but_not_change_it(
    db_session: AsyncSession,
) -> None:
    async def can(privilege: str, table: str) -> bool:
        result = await db_session.execute(
            text("SELECT has_table_privilege('proofrail_app', :t, :p)"),
            {"t": table, "p": privilege},
        )
        return bool(result.scalar_one())

    assert await can("INSERT", "evidence") and await can("SELECT", "evidence")
    assert not await can("UPDATE", "evidence") and not await can("DELETE", "evidence")
    assert await can("UPDATE", "claims") and not await can("DELETE", "claims")


async def test_evidence_has_append_only_triggers(db_session: AsyncSession) -> None:
    count = (
        await db_session.execute(
            text(
                "SELECT count(*) FROM pg_trigger "
                "WHERE tgrelid = CAST('public.evidence' AS regclass) AND NOT tgisinternal"
            )
        )
    ).scalar_one()
    assert count >= 1
