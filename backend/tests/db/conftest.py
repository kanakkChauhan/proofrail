"""Fixtures for real-PostgreSQL DB tests with per-test transaction rollback."""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import build_engine


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """Provide an AsyncSession wrapped in an outer transaction that always rolls back.

    Invariant: every test leaves the database in its pre-test state so tests
    are completely order-independent. Use `async with db_session.begin_nested():`
    around expected IntegrityError statements.
    """
    engine = build_engine()
    try:
        async with engine.connect() as conn:
            outer_tx = await conn.begin()
            session = AsyncSession(
                bind=conn,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
            try:
                yield session
            finally:
                await session.close()
                await outer_tx.rollback()
    finally:
        await engine.dispose()
