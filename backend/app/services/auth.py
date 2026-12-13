"""Authentication service: login, session authentication, logout.

Invariants:
- The service owns commit boundaries; repositories never commit.
- After a commit no further query runs without re-setting the tenant context,
  because set_tenant_context is transaction-local.
- Every credential failure returns the same message and error code.
"""

import asyncio
import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.audit import append_audit_event
from app.db.repositories import auth as auth_repo
from app.db.session import set_tenant_context
from app.domain.auth import (
    UNIFORM_LOGIN_FAILURE_MESSAGE,
    LockoutPolicy,
    Principal,
    RateLimitState,
    SessionPolicy,
    SessionState,
    is_locked,
    new_session_expiry,
    normalize_email,
    parse_session_cookie,
    register_failure,
    session_rejection_reason,
)
from app.domain.errors import AuthenticationError, RateLimitedError
from app.security.passwords import PasswordService
from app.security.tokens import generate_token, hash_bucket_key, hash_token

LOGIN_SCOPE = "login_user"
SESSION_AUTH_MESSAGE = "Authentication required."
USER_AGENT_MAX_LENGTH = 256


@dataclass(frozen=True)
class LoginResult:
    """Values the HTTP layer needs after a successful login."""

    cookie_value: str
    csrf_token: str
    expires_at: datetime
    org_id: UUID
    user_id: UUID
    display_name: str


def _clean_ip(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


class AuthService:
    """Login, session lookup, and logout with Postgres-backed lockout."""

    def __init__(
        self,
        settings: Settings,
        passwords: PasswordService,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._passwords = passwords
        self._clock: Callable[[], datetime] = clock if clock is not None else _utc_now
        self._session_policy = SessionPolicy(
            absolute_ttl=timedelta(seconds=settings.session_absolute_ttl_seconds),
            idle_ttl=timedelta(seconds=settings.session_idle_ttl_seconds),
        )
        self._lockout_policy = LockoutPolicy(
            max_attempts=settings.auth_max_failed_attempts,
            window=timedelta(seconds=settings.auth_rate_limit_window_seconds),
            lockout=timedelta(seconds=settings.auth_lockout_seconds),
        )

    async def login(
        self,
        session: AsyncSession,
        *,
        org_slug: str,
        email: str,
        password: str,
        ip: str | None,
        user_agent: str | None,
        request_id: str,
    ) -> LoginResult:
        """Authenticate and create a session, or raise AuthenticationError/RateLimitedError."""
        now = self._clock()
        org = await auth_repo.get_org_by_slug(session, org_slug)
        if org is None:
            await asyncio.to_thread(self._passwords.verify_dummy, password)
            raise AuthenticationError(UNIFORM_LOGIN_FAILURE_MESSAGE)
        org_id = org.id
        await set_tenant_context(session, org_id)

        normalized = normalize_email(email)
        limit_row = await auth_repo.lock_rate_limit(
            session,
            org_id=org_id,
            scope=LOGIN_SCOPE,
            bucket_key=hash_bucket_key(normalized),
            now=now,
        )
        state = RateLimitState(
            attempts=limit_row.attempts,
            window_started_at=limit_row.window_started_at,
            locked_until=limit_row.locked_until,
        )
        if is_locked(state, now):
            raise RateLimitedError("Too many failed attempts. Try again later.")

        user = await auth_repo.get_user_by_email(session, org_id, normalized)
        if user is None or user.status != "active":
            await asyncio.to_thread(self._passwords.verify_dummy, password)
            await self._record_failure(session, org_id, None, limit_row, state, now, request_id)
        verified = await asyncio.to_thread(self._passwords.verify, user.password_hash, password)
        if not verified:
            await self._record_failure(session, org_id, user.id, limit_row, state, now, request_id)

        token = generate_token()
        csrf_token = generate_token()
        expires_at = new_session_expiry(now, self._session_policy)
        session_id = await auth_repo.create_session(
            session,
            org_id=org_id,
            user_id=user.id,
            token_hash=hash_token(token),
            csrf_hash=hash_token(csrf_token),
            expires_at=expires_at,
            last_seen_at=now,
            ip=_clean_ip(ip),
            user_agent=user_agent[:USER_AGENT_MAX_LENGTH] if user_agent else None,
        )
        user.last_login_at = now
        await session.delete(limit_row)
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="auth.login.succeeded",
            actor_ref=f"user:{user.id}",
            subject_type="user",
            subject_id=user.id,
            payload={"session_id": str(session_id)},
            request_id=request_id,
            created_at=now,
        )
        result = LoginResult(
            cookie_value=f"{org_id}.{token}",
            csrf_token=csrf_token,
            expires_at=expires_at,
            org_id=org_id,
            user_id=user.id,
            display_name=user.display_name,
        )
        await session.commit()
        return result

    async def authenticate_session(
        self,
        session: AsyncSession,
        cookie_value: str | None,
    ) -> Principal:
        """Resolve a session cookie to a Principal, or raise AuthenticationError.

        Does not commit: the caller's transaction (and tenant context) stays open.
        """
        parsed = parse_session_cookie(cookie_value) if cookie_value else None
        if parsed is None:
            raise AuthenticationError(SESSION_AUTH_MESSAGE)
        org_id, token = parsed
        await set_tenant_context(session, org_id)
        row = await auth_repo.get_session_by_token_hash(session, org_id, hash_token(token))
        if row is None:
            raise AuthenticationError(SESSION_AUTH_MESSAGE)
        now = self._clock()
        state = SessionState(
            expires_at=row.expires_at,
            last_seen_at=row.last_seen_at,
            revoked_at=row.revoked_at,
        )
        if session_rejection_reason(state, now, self._session_policy) is not None:
            raise AuthenticationError(SESSION_AUTH_MESSAGE)
        user = await auth_repo.get_user(session, row.user_id)
        if user is None or user.status != "active":
            raise AuthenticationError(SESSION_AUTH_MESSAGE)
        roles, permissions = await auth_repo.get_roles_and_permissions(session, user.id)
        row.last_seen_at = now
        return Principal(
            org_id=org_id,
            user_id=user.id,
            session_id=row.id,
            display_name=user.display_name,
            roles=roles,
            permissions=permissions,
            csrf_hash=bytes(row.csrf_hash),
        )

    async def logout(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        request_id: str,
    ) -> None:
        """Revoke the current session and audit it in the same transaction."""
        now = self._clock()
        await set_tenant_context(session, principal.org_id)
        await auth_repo.revoke_session(session, principal.session_id, now)
        await append_audit_event(
            session,
            org_id=principal.org_id,
            event_type="auth.logout",
            actor_ref=f"user:{principal.user_id}",
            subject_type="user",
            subject_id=principal.user_id,
            payload={"session_id": str(principal.session_id)},
            request_id=request_id,
            created_at=now,
        )
        await session.commit()

    async def _record_failure(
        self,
        session: AsyncSession,
        org_id: UUID,
        user_id: UUID | None,
        limit_row: "auth_repo.RateLimit",
        state: RateLimitState,
        now: datetime,
        request_id: str,
    ) -> NoReturn:
        """Persist the failure counter and audit row, commit, then raise.

        Invariant: nothing queries after the commit; the tenant setting is gone.
        """
        new_state = register_failure(state, now, self._lockout_policy)
        limit_row.attempts = new_state.attempts
        limit_row.window_started_at = new_state.window_started_at
        limit_row.locked_until = new_state.locked_until
        limit_row.updated_at = now
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="auth.login.failed",
            actor_ref="anonymous",
            subject_type="user" if user_id is not None else "organization",
            subject_id=user_id if user_id is not None else org_id,
            payload={
                "attempts": new_state.attempts,
                "locked": new_state.locked_until is not None,
            },
            request_id=request_id,
            created_at=now,
        )
        await session.commit()
        raise AuthenticationError(UNIFORM_LOGIN_FAILURE_MESSAGE)


def _utc_now() -> datetime:
    return datetime.now(UTC)
