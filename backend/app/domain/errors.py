"""Pure domain error hierarchy with stable problem+json error codes (D-007)."""

from collections.abc import Mapping
from enum import StrEnum


class ErrorCode(StrEnum):
    """Stable machine-readable domain error codes."""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    STALE_EVIDENCE = "STALE_EVIDENCE"
    POLICY_MISSING = "POLICY_MISSING"
    POLICY_AMBIGUOUS = "POLICY_AMBIGUOUS"
    ILLEGAL_TRANSITION = "ILLEGAL_TRANSITION"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    FORBIDDEN = "FORBIDDEN"
    RATE_LIMITED = "RATE_LIMITED"
    SENSITIVE_FIELD_USE_WORKFLOW = "SENSITIVE_FIELD_USE_WORKFLOW"
    NOT_FOUND = "NOT_FOUND"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"


class DomainError(Exception):
    """Base exception for all pure domain invariant violations.

    Invariant: message and details must never contain raw account numbers,
    PINs, secrets, or full sensitive identifiers; use lengths or reason codes.
    """

    default_code: ErrorCode = ErrorCode.VALIDATION_ERROR

    def __init__(
        self,
        message: str,
        *,
        code: ErrorCode | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        self.code: ErrorCode = code if code is not None else self.default_code
        self.message: str = message
        self.details: dict[str, object] = dict(details) if details is not None else {}
        super().__init__(message)


class ValidationError(DomainError):
    """Input or invariant validation failed."""

    default_code = ErrorCode.VALIDATION_ERROR


class StaleEvidenceError(DomainError):
    """Action attempted against an outdated evidence epoch."""

    default_code = ErrorCode.STALE_EVIDENCE


class PolicyMissingError(DomainError):
    """Required policy rule or supporting citation is missing."""

    default_code = ErrorCode.POLICY_MISSING


class PolicyAmbiguousError(DomainError):
    """Multiple conflicting policy rules match without clear precedence."""

    default_code = ErrorCode.POLICY_AMBIGUOUS


class IllegalTransitionError(DomainError):
    """Requested state-machine transition is not permitted."""

    default_code = ErrorCode.ILLEGAL_TRANSITION


class IdempotencyConflictError(DomainError):
    """Idempotency key was reused with a different request payload."""

    default_code = ErrorCode.IDEMPOTENCY_CONFLICT


class VersionConflictError(DomainError):
    """Optimistic concurrency row_version mismatch."""

    default_code = ErrorCode.VERSION_CONFLICT


class ForbiddenError(DomainError):
    """Principal lacks authority to perform the requested action."""

    default_code = ErrorCode.FORBIDDEN


class RateLimitedError(DomainError):
    """Caller exceeded the configured rate limit."""

    default_code = ErrorCode.RATE_LIMITED


class SensitiveFieldUseWorkflowError(DomainError):
    """Sensitive field cannot be mutated directly; use the controlled workflow."""

    default_code = ErrorCode.SENSITIVE_FIELD_USE_WORKFLOW


class NotFoundError(DomainError):
    """Requested domain entity does not exist."""

    default_code = ErrorCode.NOT_FOUND


class AuthenticationError(DomainError):
    """Credentials or session are missing, invalid, expired, or revoked."""

    default_code = ErrorCode.UNAUTHENTICATED


class PayloadTooLargeError(DomainError):
    """Uploaded content exceeds the configured size limit."""

    default_code = ErrorCode.PAYLOAD_TOO_LARGE


class UnsupportedMediaTypeError(DomainError):
    """Uploaded content is not one of the allowed file types."""

    default_code = ErrorCode.UNSUPPORTED_MEDIA_TYPE


class DependencyUnavailableError(DomainError):
    """A required backing service (such as object storage) is unavailable."""

    default_code = ErrorCode.DEPENDENCY_UNAVAILABLE


class BudgetExceededError(DomainError):
    """A model call would push spending past the configured budget."""

    default_code = ErrorCode.BUDGET_EXCEEDED
