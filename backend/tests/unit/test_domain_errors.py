"""Unit tests for the pure domain error hierarchy."""

from app.domain.errors import (
    DomainError,
    ErrorCode,
    ForbiddenError,
    IdempotencyConflictError,
    IllegalTransitionError,
    NotFoundError,
    PolicyAmbiguousError,
    PolicyMissingError,
    RateLimitedError,
    SensitiveFieldUseWorkflowError,
    StaleEvidenceError,
    ValidationError,
    VersionConflictError,
)


def test_error_codes_match_frozen_set() -> None:
    """All 16 spec + owner error codes exist with exact string values."""
    expected = {
        "VALIDATION_ERROR",
        "STALE_EVIDENCE",
        "POLICY_MISSING",
        "POLICY_AMBIGUOUS",
        "ILLEGAL_TRANSITION",
        "IDEMPOTENCY_CONFLICT",
        "VERSION_CONFLICT",
        "FORBIDDEN",
        "RATE_LIMITED",
        "SENSITIVE_FIELD_USE_WORKFLOW",
        "NOT_FOUND",
        "UNAUTHENTICATED",
        "PAYLOAD_TOO_LARGE",
        "UNSUPPORTED_MEDIA_TYPE",
        "DEPENDENCY_UNAVAILABLE",
        "BUDGET_EXCEEDED",
    }
    assert {code.value for code in ErrorCode} == expected


def test_domain_error_copies_details_and_preserves_attributes() -> None:
    """DomainError stores code, message, and a defensive copy of details."""
    source: dict[str, object] = {"field": "amount_paise", "reason": "expected_int"}
    err = ValidationError("Invalid amount", details=source)
    source["reason"] = "mutated"

    assert isinstance(err, DomainError)
    assert err.code == ErrorCode.VALIDATION_ERROR
    assert err.message == "Invalid amount"
    assert err.details == {"field": "amount_paise", "reason": "expected_int"}


def test_subclasses_carry_expected_default_codes() -> None:
    """Each concrete DomainError subclass carries its stable ErrorCode."""
    cases: list[tuple[DomainError, ErrorCode]] = [
        (ValidationError("m"), ErrorCode.VALIDATION_ERROR),
        (StaleEvidenceError("m"), ErrorCode.STALE_EVIDENCE),
        (PolicyMissingError("m"), ErrorCode.POLICY_MISSING),
        (PolicyAmbiguousError("m"), ErrorCode.POLICY_AMBIGUOUS),
        (IllegalTransitionError("m"), ErrorCode.ILLEGAL_TRANSITION),
        (IdempotencyConflictError("m"), ErrorCode.IDEMPOTENCY_CONFLICT),
        (VersionConflictError("m"), ErrorCode.VERSION_CONFLICT),
        (ForbiddenError("m"), ErrorCode.FORBIDDEN),
        (RateLimitedError("m"), ErrorCode.RATE_LIMITED),
        (SensitiveFieldUseWorkflowError("m"), ErrorCode.SENSITIVE_FIELD_USE_WORKFLOW),
        (NotFoundError("m"), ErrorCode.NOT_FOUND),
    ]
    for err, expected_code in cases:
        assert err.code == expected_code
