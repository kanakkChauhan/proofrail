"""Async SQLAlchemy engine and session factory."""

from collections.abc import AsyncIterator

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
