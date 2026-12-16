"""RFC 9457 problem+json mapping for domain errors."""

from fastapi import Request
from fastapi.responses import JSONResponse

from app.domain.errors import DomainError, ErrorCode

_STATUS_BY_CODE: dict[ErrorCode, int] = {
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.DEPENDENCY_UNAVAILABLE: 503,
    ErrorCode.BUDGET_EXCEEDED: 429,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.POLICY_MISSING: 422,
    ErrorCode.POLICY_AMBIGUOUS: 422,
    ErrorCode.SENSITIVE_FIELD_USE_WORKFLOW: 422,
    ErrorCode.ILLEGAL_TRANSITION: 409,
    ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.STALE_EVIDENCE: 409,
}


async def domain_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Render a DomainError as application/problem+json.

    Invariant: DomainError messages and details never contain secrets (D-007).
    """
    if not isinstance(exc, DomainError):
        raise exc
    status = _STATUS_BY_CODE.get(exc.code, 400)
    body: dict[str, object] = {
        "type": f"urn:proofrail:error:{exc.code.value.lower()}",
        "title": exc.code.value,
        "status": status,
        "detail": exc.message,
        "code": exc.code.value,
    }
    if exc.details:
        body["details"] = exc.details
    return JSONResponse(body, status_code=status, media_type="application/problem+json")
