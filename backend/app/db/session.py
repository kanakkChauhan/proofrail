"""Async SQLAlchemy engine, session factory, and tenant context helper."""

from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings


def build_engine(database_url: str | None = None) -> AsyncEngine:
    """Create an async SQLAlchemy engine for PostgreSQL (asyncpg)."""
    url = database_url if database_url is not None else get_settings().database_url
    return create_async_engine(url, pool_pre_ping=True)


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory with expire_on_commit disabled."""
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def session_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Yield an AsyncSession and ensure it closes when the scope exits.

    Invariant: callers (services) own commit/rollback boundaries.
    """
    async with session_factory() as session:
        yield session


async def set_tenant_context(session: AsyncSession, org_id: UUID) -> None:
    """Bind app.org_id locally to the current transaction for PostgreSQL RLS.

    Invariant: is_local=true ensures the setting never leaks across pooled
    connections after COMMIT or ROLLBACK.
    """
    await session.execute(
        text("SELECT set_config('app.org_id', :org_id, true)"),
        {"org_id": str(org_id)},
    )
