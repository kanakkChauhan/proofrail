"""Pure authentication, session, and lockout rules (no I/O, no framework imports)."""

import string
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

UNIFORM_LOGIN_FAILURE_MESSAGE = "Invalid credentials."

TOKEN_MIN_LENGTH = 32
TOKEN_MAX_LENGTH = 128
_TOKEN_ALPHABET = frozenset(string.ascii_letters + string.digits + "-_")

SessionRejection = Literal["revoked", "expired", "idle"]


@dataclass(frozen=True)
class SessionPolicy:
    """Session lifetime limits."""

    absolute_ttl: timedelta
    idle_ttl: timedelta


@dataclass(frozen=True)
class SessionState:
    """Stored timestamps that decide whether a session is still usable."""

    expires_at: datetime
    last_seen_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True)
class LockoutPolicy:
    """Failed-login limits: attempts allowed per window, then a lockout period."""

    max_attempts: int
    window: timedelta
    lockout: timedelta


@dataclass(frozen=True)
class RateLimitState:
    """Stored failed-attempt counter for one bucket."""

    attempts: int
    window_started_at: datetime
    locked_until: datetime | None


@dataclass(frozen=True)
class Principal:
    """Authenticated human user for the current request."""

    org_id: UUID
    user_id: UUID
    session_id: UUID
    display_name: str
    roles: frozenset[str]
    permissions: frozenset[str]
    csrf_hash: bytes = field(repr=False)


def normalize_email(email: str) -> str:
    """Normalize an email address for lookup and rate-limit bucketing."""
    return email.strip().lower()


def parse_session_cookie(value: str) -> tuple[UUID, str] | None:
    """Split '<org_id>.<token>' into its parts, or return None if malformed.

    Invariant: the org_id must be a canonical lowercase UUID and the token must
    be URL-safe base64 characters of bounded length. Nothing here touches the DB.
    """
    org_part, separator, token = value.partition(".")
    if not separator:
        return None
    try:
        org_id = UUID(org_part)
    except ValueError:
        return None
    if str(org_id) != org_part:
        return None
    if not TOKEN_MIN_LENGTH <= len(token) <= TOKEN_MAX_LENGTH:
        return None
    if not all(ch in _TOKEN_ALPHABET for ch in token):
        return None
    return org_id, token


def session_rejection_reason(
    state: SessionState,
    now: datetime,
    policy: SessionPolicy,
) -> SessionRejection | None:
    """Return why a session must be rejected, or None if it is usable.

    Boundaries: expired when now >= expires_at; idle when now >= last_seen_at + idle_ttl.
    """
    if state.revoked_at is not None:
        return "revoked"
    if now >= state.expires_at:
        return "expired"
    if now >= state.last_seen_at + policy.idle_ttl:
        return "idle"
    return None


def new_session_expiry(now: datetime, policy: SessionPolicy) -> datetime:
    """Absolute expiry time for a session created at `now`."""
    return now + policy.absolute_ttl


def is_locked(state: RateLimitState | None, now: datetime) -> bool:
    """True while a lockout is in force."""
    return state is not None and state.locked_until is not None and now < state.locked_until


def register_failure(
    state: RateLimitState | None,
    now: datetime,
    policy: LockoutPolicy,
) -> RateLimitState:
    """Return the counter after one more failed attempt at `now`.

    A missing, stale-window, or expired-lock state starts a fresh window. The
    attempt that reaches max_attempts sets locked_until.
    """
    if state is None or _is_stale(state, now, policy):
        state = RateLimitState(attempts=0, window_started_at=now, locked_until=None)
    attempts = state.attempts + 1
    locked_until = state.locked_until
    if attempts >= policy.max_attempts:
        locked_until = now + policy.lockout
    return RateLimitState(
        attempts=attempts,
        window_started_at=state.window_started_at,
        locked_until=locked_until,
    )


def _is_stale(state: RateLimitState, now: datetime, policy: LockoutPolicy) -> bool:
    if state.locked_until is not None:
        return now >= state.locked_until
    return now >= state.window_started_at + policy.window
