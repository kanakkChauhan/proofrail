"""The app role can move invoice status and bump the row version for the guard."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def test_app_role_can_update_status_and_row_version(db_session: AsyncSession) -> None:
    for column in ("status", "row_version"):
        row = await db_session.execute(
            text("SELECT has_column_privilege('proofrail_app', 'invoices', :c, 'UPDATE')"),
            {"c": column},
        )
        assert row.scalar_one() is True
