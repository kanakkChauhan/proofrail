"""Authentication routes: login, logout, current user."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import (
    AuthSvc,
    CurrentPrincipal,
    DbSession,
    RequestId,
    require_csrf,
)
from app.config import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    """Credentials for a tenant user."""

    model_config = ConfigDict(extra="forbid")

    org_slug: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class LoginUser(BaseModel):
    """User summary returned at login."""

    id: UUID
    display_name: str


class LoginResponse(BaseModel):
    """Login result. The session itself travels only in the HttpOnly cookie."""

    csrf_token: str
    expires_at: datetime
    user: LoginUser


class MeResponse(BaseModel):
    """The authenticated principal."""

    user_id: UUID
    org_id: UUID
    display_name: str
    roles: list[str]
    permissions: list[str]


class StatusResponse(BaseModel):
    """Simple status payload."""

    status: str


@router.post("/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: DbSession,
    auth: AuthSvc,
    request_id: RequestId,
) -> LoginResponse:
    """Authenticate and set the session cookie."""
    settings = get_settings()
    result = await auth.login(
        session,
        org_slug=body.org_slug,
        email=body.email,
        password=body.password,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        request_id=request_id,
    )
    response.set_cookie(
        key=settings.session_cookie_name,
        value=result.cookie_value,
        max_age=settings.session_absolute_ttl_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite,
        path="/",
    )
    return LoginResponse(
        csrf_token=result.csrf_token,
        expires_at=result.expires_at,
        user=LoginUser(id=result.user_id, display_name=result.display_name),
    )


@router.get("/me", response_model=MeResponse)
async def me(principal: CurrentPrincipal, session: DbSession) -> MeResponse:
    """Return the current principal and persist the refreshed last_seen_at."""
    await session.commit()
    return MeResponse(
        user_id=principal.user_id,
        org_id=principal.org_id,
        display_name=principal.display_name,
        roles=sorted(principal.roles),
        permissions=sorted(principal.permissions),
    )


@router.post("/logout", response_model=StatusResponse, dependencies=[Depends(require_csrf)])
async def logout(
    principal: CurrentPrincipal,
    response: Response,
    session: DbSession,
    auth: AuthSvc,
    request_id: RequestId,
) -> StatusResponse:
    """Revoke the current session and clear the cookie."""
    await auth.logout(session, principal, request_id=request_id)
    response.delete_cookie(get_settings().session_cookie_name, path="/")
    return StatusResponse(status="logged_out")
