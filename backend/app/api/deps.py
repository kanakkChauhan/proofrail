"""FastAPI dependencies: DB session, authenticated principal, CSRF, permissions."""

from collections.abc import AsyncIterator, Callable
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.domain.auth import Principal
from app.domain.errors import ForbiddenError
from app.security.tokens import verify_token
from app.services.auth import AuthService
from app.services.documents import DocumentService

REQUEST_ID_MAX_LENGTH = 64


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield one AsyncSession per request from the app's proofrail_app engine."""
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        yield session


def get_auth_service(request: Request) -> AuthService:
    """Return the application's AuthService."""
    service: AuthService = request.app.state.auth_service
    return service


def get_request_id(request: Request) -> str:
    """Use a sane caller-supplied X-Request-ID, otherwise generate one."""
    supplied = request.headers.get("x-request-id", "")
    if 0 < len(supplied) <= REQUEST_ID_MAX_LENGTH and supplied.isascii() and supplied.isprintable():
        return supplied
    return str(uuid4())


DbSession = Annotated[AsyncSession, Depends(get_db_session)]
AuthSvc = Annotated[AuthService, Depends(get_auth_service)]
RequestId = Annotated[str, Depends(get_request_id)]


async def get_current_principal(
    request: Request,
    session: DbSession,
    auth: AuthSvc,
) -> Principal:
    """Authenticate the session cookie. Leaves the transaction open for the route."""
    cookie = request.cookies.get(get_settings().session_cookie_name)
    return await auth.authenticate_session(session, cookie)


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


def require_csrf(request: Request, principal: CurrentPrincipal) -> None:
    """Require a valid X-CSRF-Token header on mutating authenticated routes."""
    token = request.headers.get(get_settings().csrf_header_name)
    if token is None or not verify_token(token, principal.csrf_hash):
        raise ForbiddenError("CSRF token missing or invalid.")


def require_permission(permission: str) -> Callable[..., Principal]:
    """Build a dependency that requires the principal to hold `permission`."""

    def checker(principal: CurrentPrincipal) -> Principal:
        if permission not in principal.permissions:
            raise ForbiddenError("Permission denied.", details={"permission": permission})
        return principal

    return checker


def get_document_service(request: Request) -> DocumentService:
    """Return the application's DocumentService."""
    service: DocumentService = request.app.state.document_service
    return service


DocSvc = Annotated[DocumentService, Depends(get_document_service)]
