"""Persistence queries for authentication (repositories never commit)."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Text, cast, insert, literal, select, update
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.identity import Organization, RolePermission, User, UserRole
from app.db.models.identity import Session as UserSession
from app.db.models.rate_limits import RateLimit


async def get_org_by_slug(session: AsyncSession, slug: str) -> Organization | None:
    """Look up an organization by slug (organizations has no RLS)."""
    stmt = (
        select(Organization)
        .where(Organization.slug == slug)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_user_by_email(session: AsyncSession, org_id: UUID, email: str) -> User | None:
    """Look up a user by normalized email inside the current tenant."""
    stmt = (
        select(User)
        .where(User.org_id == org_id, User.email == email)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_user(session: AsyncSession, user_id: UUID) -> User | None:
    """Look up a user by id inside the current tenant."""
    stmt = select(User).where(User.id == user_id).execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_rate_limit(
    session: AsyncSession,
    *,
    org_id: UUID,
    scope: str,
    bucket_key: str,
    now: datetime,
) -> RateLimit:
    """Create the counter row if missing, then lock it for this transaction.

    Invariant: concurrent attempts on one bucket are serialized by the row lock,
    so parallel guesses cannot all observe the same attempt count.
    """
    insert_stmt = (
        pg_insert(RateLimit)
        .values(
            org_id=org_id,
            scope=scope,
            bucket_key=bucket_key,
            window_started_at=now,
            attempts=0,
        )
        .on_conflict_do_nothing(constraint="uq_rate_limits_org_id_scope_bucket_key")
    )
    await session.execute(insert_stmt)
    select_stmt = (
        select(RateLimit)
        .where(
            RateLimit.org_id == org_id,
            RateLimit.scope == scope,
            RateLimit.bucket_key == bucket_key,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(select_stmt)).scalar_one()


async def create_session(
    session: AsyncSession,
    *,
    org_id: UUID,
    user_id: UUID,
    token_hash: bytes,
    csrf_hash: bytes,
    expires_at: datetime,
    last_seen_at: datetime,
    ip: str | None,
    user_agent: str | None,
) -> UUID:
    """Insert a session row and return its id. The ip is cast server-side to INET."""
    ip_value = cast(literal(ip, Text), INET) if ip is not None else None
    stmt = (
        insert(UserSession)
        .values(
            org_id=org_id,
            user_id=user_id,
            token_hash=token_hash,
            csrf_hash=csrf_hash,
            expires_at=expires_at,
            last_seen_at=last_seen_at,
            ip=ip_value,
            user_agent=user_agent,
        )
        .returning(UserSession.id)
    )
    return (await session.execute(stmt)).scalar_one()


async def get_session_by_token_hash(
    session: AsyncSession,
    org_id: UUID,
    token_hash: bytes,
) -> UserSession | None:
    """Find a session by token digest; RLS plus the explicit org filter both apply."""
    stmt = (
        select(UserSession)
        .where(UserSession.org_id == org_id, UserSession.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def revoke_session(session: AsyncSession, session_id: UUID, now: datetime) -> None:
    """Mark a session revoked (idempotent)."""
    stmt = (
        update(UserSession)
        .where(UserSession.id == session_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await session.execute(stmt)


async def get_roles_and_permissions(
    session: AsyncSession,
    user_id: UUID,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return the user's role keys and the permission keys those roles grant."""
    roles_stmt = select(UserRole.role_key).where(UserRole.user_id == user_id)
    roles = (await session.execute(roles_stmt)).scalars().all()
    perms_stmt = (
        select(RolePermission.permission_key)
        .join(UserRole, UserRole.role_key == RolePermission.role_key)
        .where(UserRole.user_id == user_id)
    )
    perms = (await session.execute(perms_stmt)).scalars().all()
    return frozenset(roles), frozenset(perms)
