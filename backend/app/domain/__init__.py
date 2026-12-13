"""Pure domain layer for Proofrail (no I/O, no framework imports)."""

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
from app.domain.indian_ids import (
    UNVERIFIED_GST_STATE_CODES,
    validate_bank_account_number,
    validate_gstin_structure,
    validate_ifsc,
    validate_pan,
)
from app.domain.money import Money

__all__ = [
    "DomainError",
    "ErrorCode",
    "ForbiddenError",
    "IdempotencyConflictError",
    "IllegalTransitionError",
    "Money",
    "NotFoundError",
    "PolicyAmbiguousError",
    "PolicyMissingError",
    "RateLimitedError",
    "SensitiveFieldUseWorkflowError",
    "StaleEvidenceError",
    "UNVERIFIED_GST_STATE_CODES",
    "ValidationError",
    "VersionConflictError",
    "validate_bank_account_number",
    "validate_gstin_structure",
    "validate_ifsc",
    "validate_pan",
]
