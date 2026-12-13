"""HTTP tests for the auth routes against real Postgres as proofrail_app."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated
from uuid import uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import Depends, FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session, require_permission
from app.api.errors import domain_error_handler
from app.api.v1.auth import router as auth_router
from app.config import Settings
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.domain.auth import Principal
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-sample-value"
COOKIE = "proofrail_session"
CSRF_HEADER = "X-CSRF-Token"


@dataclass
class Env:
    client: httpx.AsyncClient
    slug: str
    email: str
    perm_key: str


@pytest.fixture
async def env(db_session: AsyncSession) -> AsyncIterator[Env]:
    passwords = PasswordService(FAST)
    org = Organization(name="HTTP Test Org", slug=f"http-{uuid4().hex[:8]}")
    db_session.add(org)
    await db_session.flush()

    email = f"user-{uuid4().hex[:6]}@synthetic.invalid"
    user = User(
        org_id=org.id,
        email=email,
        display_name="HTTP User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db_session.add(user)
    await db_session.flush()

    role_key = (await db_session.execute(select(Role.key).limit(1))).scalar_one_or_none()
    if role_key is None:
        role_key = f"role_{uuid4().hex[:8]}"
        db_session.add(Role(key=role_key, description="synthetic"))
        await db_session.flush()
    perm_key = f"test.perm.{uuid4().hex[:8]}"
    db_session.add(Permission(key=perm_key, description="synthetic"))
    await db_session.flush()
    db_session.add(RolePermission(role_key=role_key, permission_key=perm_key))
    db_session.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
    await db_session.flush()
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")

    @app.get("/guarded")
    async def guarded(
        _principal: Annotated[Principal, Depends(require_permission(perm_key))],
    ) -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/forbidden")
    async def forbidden(
        _principal: Annotated[Principal, Depends(require_permission("nobody.has.this"))],
    ) -> dict[str, str]:
        return {"ok": "no"}

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), passwords)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield Env(client=client, slug=org.slug, email=email, perm_key=perm_key)


async def _login(env: Env, password: str = SAMPLE) -> httpx.Response:
    return await env.client.post(
        "/api/v1/auth/login",
        json={"org_slug": env.slug, "email": env.email, "password": password},
    )


def _cookie_header(response: httpx.Response) -> dict[str, str]:
    raw = response.headers.get_list("set-cookie")[0]
    return {"Cookie": raw.split(";", 1)[0]}


async def test_login_sets_secure_cookie_and_me_works(env: Env) -> None:
    resp = await _login(env)
    assert resp.status_code == 200
    set_cookie = resp.headers["set-cookie"].lower()
    assert set_cookie.startswith(f"{COOKIE}=")
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "path=/" in set_cookie
    assert len(resp.json()["csrf_token"]) == 43

    me = await env.client.get("/api/v1/auth/me", headers=_cookie_header(resp))
    assert me.status_code == 200
    body = me.json()
    assert body["display_name"] == "HTTP User"
    assert env.perm_key in body["permissions"]


async def test_credential_failures_are_uniform_problem_json(env: Env) -> None:
    attempts = [
        {"org_slug": env.slug, "email": env.email, "password": SAMPLE + "x"},
        {"org_slug": env.slug, "email": "nobody@synthetic.invalid", "password": SAMPLE},
        {"org_slug": f"no-org-{uuid4().hex[:6]}", "email": env.email, "password": SAMPLE},
    ]
    bodies = []
    for payload in attempts:
        resp = await env.client.post("/api/v1/auth/login", json=payload)
        assert resp.status_code == 401
        assert resp.headers["content-type"].startswith("application/problem+json")
        assert "set-cookie" not in resp.headers
        bodies.append(resp.json())
    assert all(body["code"] == "UNAUTHENTICATED" for body in bodies)
    assert len({body["detail"] for body in bodies}) == 1


async def test_lockout_returns_429(env: Env) -> None:
    for _ in range(10):
        resp = await _login(env, SAMPLE + "x")
        assert resp.status_code == 401
    locked = await _login(env, SAMPLE)
    assert locked.status_code == 429
    assert locked.json()["code"] == "RATE_LIMITED"


async def test_me_requires_a_session(env: Env) -> None:
    resp = await env.client.get("/api/v1/auth/me")
    assert resp.status_code == 401
    assert resp.json()["code"] == "UNAUTHENTICATED"


async def test_logout_requires_valid_csrf_then_revokes(env: Env) -> None:
    login = await _login(env)
    cookie = _cookie_header(login)
    csrf = login.json()["csrf_token"]

    missing = await env.client.post("/api/v1/auth/logout", headers=cookie)
    assert missing.status_code == 403
    assert missing.json()["code"] == "FORBIDDEN"

    wrong = await env.client.post("/api/v1/auth/logout", headers={**cookie, CSRF_HEADER: "x" * 43})
    assert wrong.status_code == 403

    ok = await env.client.post("/api/v1/auth/logout", headers={**cookie, CSRF_HEADER: csrf})
    assert ok.status_code == 200

    after = await env.client.get("/api/v1/auth/me", headers=cookie)
    assert after.status_code == 401


async def test_permission_guard(env: Env) -> None:
    cookie = _cookie_header(await _login(env))
    allowed = await env.client.get("/guarded", headers=cookie)
    assert allowed.status_code == 200
    denied = await env.client.get("/forbidden", headers=cookie)
    assert denied.status_code == 403
    assert denied.json()["code"] == "FORBIDDEN"
