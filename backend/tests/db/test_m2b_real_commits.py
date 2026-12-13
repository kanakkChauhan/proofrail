"""Real-commit tests with no savepoint fixture.

Every service commit here truly ends its transaction, so the transaction-local
tenant setting disappears exactly as it does in production. Rows written by this
test persist (audit_events is append-only); each run uses a unique org slug.
"""

from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from sqlalchemy import func, select, text

from app.config import Settings, get_settings
from app.db.audit import verify_audit_chain
from app.db.models.identity import Organization, User
from app.db.models.rate_limits import RateLimit
from app.db.session import build_engine, build_session_factory, set_tenant_context
from app.domain.errors import AuthenticationError
from app.security.passwords import PasswordService
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-sample-value"


async def test_login_failure_success_and_logout_survive_real_commits() -> None:
    admin_engine = build_engine()
    app_engine = build_engine(get_settings().app_database_url.get_secret_value())
    admin_factory = build_session_factory(admin_engine)
    app_factory = build_session_factory(app_engine)
    passwords = PasswordService(FAST)
    slug = f"commit-{uuid4().hex[:8]}"
    email = f"user-{uuid4().hex[:6]}@synthetic.invalid"
    try:
        async with admin_factory() as seed:
            org = Organization(name="Real Commit Org", slug=slug)
            seed.add(org)
            await seed.flush()
            user = User(
                org_id=org.id,
                email=email,
                display_name="Commit User",
                password_hash=passwords.hash_password(SAMPLE),
                status="active",
            )
            seed.add(user)
            await seed.commit()
            org_id, user_id = org.id, user.id

        async with app_factory() as probe:
            who = (await probe.execute(text("SELECT current_user"))).scalar_one()
            assert who == "proofrail_app"

        service = AuthService(Settings(), passwords)

        # 1. A failed login commits its counter and audit row, then raises.
        async with app_factory() as s:
            with pytest.raises(AuthenticationError):
                await service.login(
                    s,
                    org_slug=slug,
                    email=email,
                    password=SAMPLE + "x",
                    ip=None,
                    user_agent=None,
                    request_id="req-fail",
                )
        async with app_factory() as s:
            await set_tenant_context(s, org_id)
            attempts = (
                await s.execute(select(RateLimit.attempts).where(RateLimit.org_id == org_id))
            ).scalar_one()
            assert attempts == 1

        # 2. A successful login commits the session and resets the counter.
        async with app_factory() as s:
            result = await service.login(
                s,
                org_slug=slug,
                email=email,
                password=SAMPLE,
                ip="203.0.113.9",
                user_agent="pytest",
                request_id="req-ok",
            )
        async with app_factory() as s:
            await set_tenant_context(s, org_id)
            remaining = (
                await s.execute(
                    select(func.count()).select_from(RateLimit).where(RateLimit.org_id == org_id)
                )
            ).scalar_one()
            assert remaining == 0

        # 3. The session is usable from a brand-new transaction.
        async with app_factory() as s:
            principal = await service.authenticate_session(s, result.cookie_value)
            assert principal.user_id == user_id
            await s.commit()

        # 4. Logout commits the revocation; the session is then dead.
        async with app_factory() as s:
            principal = await service.authenticate_session(s, result.cookie_value)
            await service.logout(s, principal, request_id="req-logout")
        async with app_factory() as s:
            with pytest.raises(AuthenticationError):
                await service.authenticate_session(s, result.cookie_value)

        # 5. The audit chain is intact: failed, succeeded, logout.
        async with app_factory() as s:
            await set_tenant_context(s, org_id)
            verification = await verify_audit_chain(s, org_id)
            assert verification.valid
            assert verification.checked_count == 3
    finally:
        await app_engine.dispose()
        await admin_engine.dispose()
