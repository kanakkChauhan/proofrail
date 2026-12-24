"""Pure domain validation for M12 vendor master and pre-registered contacts."""

import re

from app.domain.errors import IllegalTransitionError, ValidationError

VENDOR_STATUSES: frozenset[str] = frozenset({"active", "on_hold", "blocked"})
CONTACT_KINDS: frozenset[str] = frozenset({"phone", "email"})
CONTACT_STATUSES: frozenset[str] = frozenset({"active", "frozen", "superseded"})
CONTACT_REGISTERED_VIA: frozenset[str] = frozenset({"onboarding", "verified_change", "seed"})

_PHONE_RE = re.compile(r"^\+?[0-9]{7,16}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,31}$")


def normalize_vendor_code(code: str) -> str:
    """Normalize and validate a vendor code (2-32 chars, alphanumeric/underscore/hyphen)."""
    norm = code.strip().upper()
    if not _CODE_RE.match(norm):
        raise ValidationError(
            "Vendor code must be 2-32 alphanumeric, hyphen, or underscore characters.",
            details={"field": "code"},
        )
    return norm


def validate_vendor_status_transition(*, current_status: str, target_status: str) -> None:
    """Validate transitions between active, on_hold, and blocked vendor statuses."""
    if target_status not in VENDOR_STATUSES:
        raise ValidationError(
            f"Invalid vendor status '{target_status}'.",
            details={"field": "status"},
        )
    if current_status == target_status:
        raise IllegalTransitionError(
            f"Vendor is already in status '{current_status}'.",
            details={"reason": "vendor_status_unchanged", "status": current_status},
        )


def normalize_contact_payload(
    *, kind: str, value: str, registered_via: str
) -> tuple[str, str, str]:
    """Validate and normalize a pre-registered vendor contact (phone or email)."""
    norm_kind = kind.strip().lower()
    if norm_kind not in CONTACT_KINDS:
        raise ValidationError(
            f"Unsupported contact kind '{kind}'.",
            details={"field": "kind"},
        )
    norm_via = registered_via.strip().lower()
    if norm_via not in CONTACT_REGISTERED_VIA:
        raise ValidationError(
            f"Unsupported registered_via '{registered_via}'.",
            details={"field": "registered_via"},
        )
    raw = value.strip()
    if norm_kind == "phone":
        cleaned = re.sub(r"[\s\-()]", "", raw)
        if not _PHONE_RE.match(cleaned):
            raise ValidationError(
                "Phone contact must contain 7-16 digits with optional leading '+'.",
                details={"field": "value"},
            )
        return norm_kind, cleaned, norm_via
    lowered = raw.lower()
    if len(lowered) > 254 or not _EMAIL_RE.match(lowered):
        raise ValidationError(
            "Email contact must be a valid email address.",
            details={"field": "value"},
        )
    return norm_kind, lowered, norm_via


def validate_contact_status_transition(*, current_status: str, target_status: str) -> None:
    """Validate contact lifecycle transitions; superseded contacts are terminal."""
    if target_status not in CONTACT_STATUSES:
        raise ValidationError(
            f"Invalid contact status '{target_status}'.",
            details={"field": "status"},
        )
    if current_status == "superseded":
        raise IllegalTransitionError(
            "Superseded vendor contacts cannot be modified.",
            details={"reason": "contact_superseded_terminal"},
        )
    if current_status == target_status:
        raise IllegalTransitionError(
            f"Contact is already '{current_status}'.",
            details={"reason": "contact_status_unchanged"},
        )
