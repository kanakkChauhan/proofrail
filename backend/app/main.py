"""Proofrail FastAPI application entrypoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.errors import domain_error_handler
from app.api.middleware import MULTIPART_OVERHEAD_BYTES, ContentLengthLimitMiddleware
from app.api.v1.agent import router as agent_router
from app.api.v1.approvals import router as approvals_router
from app.api.v1.auth import router as auth_router
from app.api.v1.bank_changes import router as bank_changes_router
from app.api.v1.documents import router as documents_router
from app.api.v1.invoices import router as invoices_router
from app.api.v1.ledger import router as ledger_router
from app.api.v1.ops import router as ops_router
from app.api.v1.payments import router as payments_router
from app.api.v1.policies import router as policies_router
from app.api.v1.vendors import router as vendors_router
from app.config import get_settings
from app.db.session import build_engine, build_session_factory
from app.domain.errors import DomainError
from app.observability import RequestMetrics, RequestObservabilityMiddleware
from app.security.passwords import PasswordService
from app.services.auth import AuthService
from app.services.documents import DocumentService
from app.services.jobs import JobRunner
from app.storage.object_store import S3ObjectStore


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the proofrail_app engine and services; dispose the engine on shutdown.

    Invariant: the API connects as proofrail_app (app_database_url), never as the
    superuser, so row-level security applies. The engine opens connections lazily.
    """
    settings = get_settings()
    engine = build_engine(settings.app_database_url.get_secret_value())
    factory = build_session_factory(engine)
    app.state.engine = engine
    app.state.session_factory = factory
    app.state.auth_service = AuthService(settings, PasswordService())
    app.state.document_service = DocumentService(
        settings,
        S3ObjectStore.from_settings(settings),
        JobRunner(factory, settings, "api"),
    )
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(title="Proofrail API", version="0.1.0", lifespan=lifespan)
app.state.metrics = RequestMetrics()
app.add_middleware(RequestObservabilityMiddleware, metrics=app.state.metrics)
app.add_middleware(
    ContentLengthLimitMiddleware,
    max_bytes=get_settings().max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
    path_prefix="/api/v1/documents",
)
app.add_exception_handler(DomainError, domain_error_handler)
app.include_router(auth_router, prefix="/api/v1")
app.include_router(documents_router, prefix="/api/v1")
app.include_router(invoices_router, prefix="/api/v1")
app.include_router(policies_router, prefix="/api/v1")
app.include_router(agent_router, prefix="/api/v1")
app.include_router(approvals_router, prefix="/api/v1")
app.include_router(bank_changes_router, prefix="/api/v1")
app.include_router(payments_router, prefix="/api/v1")
app.include_router(ledger_router, prefix="/api/v1")
app.include_router(vendors_router, prefix="/api/v1")
app.include_router(ops_router, prefix="/api/v1")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness probe returning a static ok payload."""
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Readiness probe verifying PostgreSQL connectivity."""
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "uninitialized"},
        )
    try:
        async with factory() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "error"},
        )
    return JSONResponse(status_code=200, content={"status": "ready", "database": "ok"})
