"""Real-Postgres tests for AuthService under the proofrail_app role."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.audit import verify_audit_chain
from app.db.models.audit import AuditEvent
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.db.models.identity import Session as UserSession
from app.db.session import set_tenant_context
from app.domain.auth import UNIFORM_LOGIN_FAILURE_MESSAGE, Principal, parse_session_cookie
from app.domain.errors import AuthenticationError, ErrorCode, RateLimitedError
from app.security.passwords import PasswordService
from app.security.tokens import hash_token, verify_token
from app.services.auth import AuthService, LoginResult

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-sample-value"
START = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


class FakeClock:
    """Controllable clock for session and lockout timing."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


@dataclass
class Ctx:
    service: AuthService
    clock: FakeClock
    db: AsyncSession
    org: Organization
    other_org: Organization
    user: User
    email: str
    role_key: str
    perm_key: str
    result: LoginResult


@pytest.fixture
def passwords() -> PasswordService:
    return PasswordService(FAST)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


async def _make_org(db: AsyncSession) -> Organization:
    org = Organization(name="Auth Test Org", slug=f"auth-{uuid4().hex[:8]}")
    db.add(org)
    await db.flush()
    return org


async def _make_user(
    db: AsyncSession,
    passwords: PasswordService,
    org: Organization,
    *,
    status: str = "active",
) -> tuple[User, str]:
    email = f"user-{uuid4().hex[:6]}@synthetic.invalid"
    user = User(
        org_id=org.id,
        email=email,
        display_name="Test User",
        password_hash=passwords.hash_password(SAMPLE),
        status=status,
    )
    db.add(user)
    await db.flush()
    return user, email


async def _grant(db: AsyncSession, org: Organization, user: User) -> tuple[str, str]:
    role_key = (await db.execute(select(Role.key).limit(1))).scalar_one_or_none()
    if role_key is None:
        role_key = f"role_{uuid4().hex[:8]}"
        db.add(Role(key=role_key, description="synthetic"))
        await db.flush()
    perm_key = f"test.perm.{uuid4().hex[:8]}"
    db.add(Permission(key=perm_key, description="synthetic"))
    await db.flush()
    db.add(RolePermission(role_key=role_key, permission_key=perm_key))
    db.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
    await db.flush()
    return role_key, perm_key


def _service(passwords: PasswordService, clock: FakeClock, **overrides: Any) -> AuthService:
    return AuthService(Settings(**overrides), passwords, clock)


async def _login(
    service: AuthService,
    db: AsyncSession,
    slug: str,
    email: str,
    password: str = SAMPLE,
) -> LoginResult:
    return await service.login(
        db,
        org_slug=slug,
        email=email,
        password=password,
        ip="203.0.113.7",
        user_agent="pytest",
        request_id="req-test",
    )


async def _setup(
    db: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
    **overrides: Any,
) -> Ctx:
    org = await _make_org(db)
    other_org = await _make_org(db)
    user, email = await _make_user(db, passwords, org)
    role_key, perm_key = await _grant(db, org, user)
    await db.execute(text("SET LOCAL ROLE proofrail_app"))
    service = _service(passwords, clock, **overrides)
    result = await _login(service, db, org.slug, email)
    return Ctx(service, clock, db, org, other_org, user, email, role_key, perm_key, result)


async def _events(db: AsyncSession, org: Organization) -> list[str]:
    await set_tenant_context(db, org.id)
    rows = (await db.execute(select(AuditEvent).where(AuditEvent.org_id == org.id))).scalars().all()
    return [row.event_type for row in sorted(rows, key=lambda e: e.seq)]


async def test_login_success_creates_session_and_audit(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(db_session, passwords, clock)
    parsed = parse_session_cookie(ctx.result.cookie_value)
    assert parsed is not None
    org_id, token = parsed
    assert org_id == ctx.org.id

    await set_tenant_context(db_session, ctx.org.id)
    row = (
        await db_session.execute(select(UserSession).where(UserSession.user_id == ctx.user.id))
    ).scalar_one()
    assert bytes(row.token_hash) == hash_token(token)
    assert bytes(row.csrf_hash) == hash_token(ctx.result.csrf_token)
    assert row.expires_at == clock.now + timedelta(hours=8)
    assert row.ip is not None
    assert ctx.user.last_login_at == clock.now

    assert await _events(db_session, ctx.org) == ["auth.login.succeeded"]
    assert (await verify_audit_chain(db_session, ctx.org.id)).valid


async def test_all_credential_failures_are_uniform(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    org = await _make_org(db_session)
    _user, email = await _make_user(db_session, passwords, org)
    _disabled, disabled_email = await _make_user(db_session, passwords, org, status="disabled")
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    service = _service(passwords, clock)

    cases = [
        (org.slug, email, SAMPLE + "x"),
        (org.slug, f"nobody-{uuid4().hex[:6]}@synthetic.invalid", SAMPLE),
        (org.slug, disabled_email, SAMPLE),
        (f"no-such-org-{uuid4().hex[:6]}", email, SAMPLE),
    ]
    messages = set()
    for slug, case_email, password in cases:
        with pytest.raises(AuthenticationError) as exc_info:
            await _login(service, db_session, slug, case_email, password)
        assert exc_info.value.code == ErrorCode.UNAUTHENTICATED
        messages.add(exc_info.value.message)
    assert messages == {UNIFORM_LOGIN_FAILURE_MESSAGE}


async def test_lockout_after_ten_failures_then_recovers(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    org = await _make_org(db_session)
    _user, email = await _make_user(db_session, passwords, org)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    service = _service(passwords, clock)

    for _ in range(10):
        with pytest.raises(AuthenticationError):
            await _login(service, db_session, org.slug, email, SAMPLE + "x")
    with pytest.raises(RateLimitedError):
        await _login(service, db_session, org.slug, email, SAMPLE)

    events = await _events(db_session, org)
    assert events == ["auth.login.failed"] * 10
    assert (await verify_audit_chain(db_session, org.id)).valid

    clock.advance(timedelta(minutes=16))
    result = await _login(service, db_session, org.slug, email, SAMPLE)
    assert parse_session_cookie(result.cookie_value) is not None


async def test_lockout_applies_to_unknown_emails_too(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    org = await _make_org(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    service = _service(passwords, clock)
    ghost = f"ghost-{uuid4().hex[:6]}@synthetic.invalid"

    for _ in range(10):
        with pytest.raises(AuthenticationError):
            await _login(service, db_session, org.slug, ghost)
    with pytest.raises(RateLimitedError):
        await _login(service, db_session, org.slug, ghost)


async def test_authenticate_returns_principal_and_refreshes_last_seen(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(db_session, passwords, clock)
    clock.advance(timedelta(minutes=10))
    principal = await ctx.service.authenticate_session(db_session, ctx.result.cookie_value)

    assert isinstance(principal, Principal)
    assert principal.user_id == ctx.user.id
    assert principal.org_id == ctx.org.id
    assert ctx.role_key in principal.roles
    assert ctx.perm_key in principal.permissions
    assert verify_token(ctx.result.csrf_token, principal.csrf_hash)
    row = await db_session.get(UserSession, principal.session_id)
    assert row is not None
    assert row.last_seen_at == clock.now


async def test_idle_session_is_rejected(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(db_session, passwords, clock)
    clock.advance(timedelta(minutes=31))
    with pytest.raises(AuthenticationError):
        await ctx.service.authenticate_session(db_session, ctx.result.cookie_value)


async def test_absolute_expiry_is_enforced(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(
        db_session,
        passwords,
        clock,
        session_absolute_ttl_seconds=600,
        session_idle_ttl_seconds=3600,
    )
    clock.advance(timedelta(minutes=9))
    await ctx.service.authenticate_session(db_session, ctx.result.cookie_value)
    clock.advance(timedelta(minutes=2))
    with pytest.raises(AuthenticationError):
        await ctx.service.authenticate_session(db_session, ctx.result.cookie_value)


async def test_logout_revokes_session_and_audits(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(db_session, passwords, clock)
    principal = await ctx.service.authenticate_session(db_session, ctx.result.cookie_value)
    await ctx.service.logout(db_session, principal, request_id="req-logout")

    with pytest.raises(AuthenticationError):
        await ctx.service.authenticate_session(db_session, ctx.result.cookie_value)
    assert await _events(db_session, ctx.org) == ["auth.login.succeeded", "auth.logout"]
    assert (await verify_audit_chain(db_session, ctx.org.id)).valid


async def test_cross_tenant_cookie_is_rejected(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(db_session, passwords, clock)
    parsed = parse_session_cookie(ctx.result.cookie_value)
    assert parsed is not None
    forged = f"{ctx.other_org.id}.{parsed[1]}"
    with pytest.raises(AuthenticationError):
        await ctx.service.authenticate_session(db_session, forged)


@pytest.mark.parametrize("cookie", [None, "", "garbage", "a.b"])
async def test_malformed_or_missing_cookie_is_rejected(
    cookie: str | None,
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(db_session, passwords, clock)
    with pytest.raises(AuthenticationError):
        await ctx.service.authenticate_session(db_session, cookie)


async def test_disabled_user_session_is_rejected(
    db_session: AsyncSession,
    passwords: PasswordService,
    clock: FakeClock,
) -> None:
    ctx = await _setup(db_session, passwords, clock)
    ctx.user.status = "disabled"
    await db_session.flush()
    with pytest.raises(AuthenticationError):
        await ctx.service.authenticate_session(db_session, ctx.result.cookie_value)
