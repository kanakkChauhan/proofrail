"""Proofrail FastAPI application entrypoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import domain_error_handler
from app.api.v1.auth import router as auth_router
from app.config import get_settings
from app.db.session import build_engine, build_session_factory
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services.auth import AuthService


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the proofrail_app engine and services; dispose the engine on shutdown.

    Invariant: the API connects as proofrail_app (app_database_url), never as the
    superuser, so row-level security applies. The engine opens connections lazily.
    """
    settings = get_settings()
    engine = build_engine(settings.app_database_url.get_secret_value())
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)
    app.state.auth_service = AuthService(settings, PasswordService())
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(title="Proofrail API", version="0.1.0", lifespan=lifespan)
app.add_exception_handler(DomainError, domain_error_handler)
app.include_router(auth_router, prefix="/api/v1")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness probe returning a static ok payload."""
    return {"status": "ok"}
