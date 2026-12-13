"""Unit tests for pure authentication, session, and lockout rules."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.auth import (
    LockoutPolicy,
    RateLimitState,
    SessionPolicy,
    SessionState,
    is_locked,
    normalize_email,
    parse_session_cookie,
    register_failure,
    session_rejection_reason,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
SESSION_POLICY = SessionPolicy(absolute_ttl=timedelta(hours=8), idle_ttl=timedelta(minutes=30))
LOCKOUT_POLICY = LockoutPolicy(
    max_attempts=10,
    window=timedelta(minutes=15),
    lockout=timedelta(minutes=15),
)
GOOD_TOKEN = "A" * 43
ORG = str(uuid4())


def test_parse_valid_cookie_round_trips() -> None:
    org_id = uuid4()
    assert parse_session_cookie(f"{org_id}.{GOOD_TOKEN}") == (org_id, GOOD_TOKEN)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "no-dot-here",
        f"not-a-uuid.{GOOD_TOKEN}",
        f"{ORG}.",
        f"{ORG}.short",
        f"{ORG}.{'A' * 129}",
        f"{ORG}.{'A' * 42} ",
        f"{ORG}.{'A' * 20}.{'B' * 20}",
        f"{ORG.upper()}.{GOOD_TOKEN}",
        f"{ORG.replace('-', '')}.{GOOD_TOKEN}",
    ],
)
def test_parse_rejects_malformed_cookies(value: str) -> None:
    assert parse_session_cookie(value) is None


def _session(expires_at: datetime, last_seen_at: datetime) -> SessionState:
    return SessionState(expires_at=expires_at, last_seen_at=last_seen_at, revoked_at=None)


def test_fresh_session_is_accepted() -> None:
    state = _session(NOW + timedelta(hours=8), NOW)
    assert session_rejection_reason(state, NOW, SESSION_POLICY) is None


def test_revoked_wins_over_expired() -> None:
    state = SessionState(
        expires_at=NOW - timedelta(hours=1),
        last_seen_at=NOW - timedelta(hours=2),
        revoked_at=NOW - timedelta(minutes=1),
    )
    assert session_rejection_reason(state, NOW, SESSION_POLICY) == "revoked"


def test_absolute_expiry_boundary() -> None:
    expires = NOW + timedelta(hours=8)
    state = _session(expires, expires - timedelta(seconds=1))
    assert session_rejection_reason(state, expires - timedelta(seconds=1), SESSION_POLICY) is None
    assert session_rejection_reason(state, expires, SESSION_POLICY) == "expired"


def test_idle_timeout_boundary() -> None:
    state = _session(NOW + timedelta(hours=8), NOW)
    just_before = NOW + timedelta(minutes=30) - timedelta(seconds=1)
    assert session_rejection_reason(state, just_before, SESSION_POLICY) is None
    at_limit = NOW + timedelta(minutes=30)
    assert session_rejection_reason(state, at_limit, SESSION_POLICY) == "idle"


def _fail(count: int) -> RateLimitState:
    state: RateLimitState | None = None
    for i in range(count):
        state = register_failure(state, NOW + timedelta(seconds=i), LOCKOUT_POLICY)
    assert state is not None
    return state


def test_nine_failures_do_not_lock() -> None:
    state = _fail(9)
    assert state.attempts == 9
    assert state.locked_until is None
    assert not is_locked(state, NOW + timedelta(seconds=10))


def test_tenth_failure_locks_until_lockout_ends() -> None:
    state = _fail(10)
    assert state.locked_until == NOW + timedelta(seconds=9) + timedelta(minutes=15)
    assert is_locked(state, state.locked_until - timedelta(seconds=1))
    assert not is_locked(state, state.locked_until)


def test_missing_state_is_not_locked() -> None:
    assert not is_locked(None, NOW)


def test_expired_window_starts_a_fresh_count() -> None:
    state = _fail(3)
    later = NOW + timedelta(minutes=16)
    fresh = register_failure(state, later, LOCKOUT_POLICY)
    assert fresh.attempts == 1
    assert fresh.window_started_at == later


def test_expired_lock_starts_a_fresh_count() -> None:
    state = _fail(10)
    assert state.locked_until is not None
    after = state.locked_until + timedelta(seconds=1)
    fresh = register_failure(state, after, LOCKOUT_POLICY)
    assert fresh.attempts == 1
    assert fresh.locked_until is None


def test_normalize_email_strips_and_lowercases() -> None:
    assert normalize_email("  User@Example.COM ") == "user@example.com"
