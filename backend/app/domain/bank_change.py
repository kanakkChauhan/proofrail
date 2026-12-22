"""Pure domain state machine and guards for M9 vendor bank-change verification."""

from datetime import datetime

from app.domain.errors import ForbiddenError, IllegalTransitionError, ValidationError


def validate_bank_change_payload(*, ifsc: str, account_last4: str) -> tuple[str, str]:
    """Normalize and validate IFSC (11 chars) and account last4 (4 digits)."""
    norm_ifsc = ifsc.strip().upper()
    norm_last4 = account_last4.strip()
    if len(norm_ifsc) != 11 or not norm_ifsc.isalnum():
        raise ValidationError("IFSC must be an 11-character alphanumeric code.")
    if len(norm_last4) != 4 or not norm_last4.isdigit():
        raise ValidationError("Account last4 must be 4 digits.")
    return norm_ifsc, norm_last4


def validate_verification_challenge(
    *,
    session_status: str,
    attempts: int,
    max_attempts: int,
    expires_at: datetime,
    now: datetime,
    code_matches: bool,
) -> str:
    """Return 'verified' or 'failed' after enforcing expiry, attempt budget, and code match."""
    if session_status != "pending":
        raise IllegalTransitionError(
            f"Verification session is already {session_status}.",
            details={"reason": "session_not_pending", "status": session_status},
        )
    if now >= expires_at:
        raise IllegalTransitionError(
            "Verification session has expired.",
            details={"reason": "session_expired"},
        )
    if attempts >= max_attempts:
        raise IllegalTransitionError(
            "Maximum verification attempts exceeded.",
            details={"reason": "max_attempts_exceeded"},
        )
    return "verified" if code_matches else "failed"


def validate_apply_bank_change(
    *,
    state: str,
    verification_status: str | None,
    approval_status: str | None,
    actor_user_id: str | None,
    requested_by: str | None,
) -> None:
    """Enforce verified callback/session, approved M8 approval, and maker-checker SoD."""
    if state not in ("VERIFIED_CALLBACK", "AWAITING_APPROVAL"):
        raise IllegalTransitionError(
            f"Bank change request cannot be applied from state {state}.",
            details={"reason": "invalid_apply_state", "state": state},
        )
    if verification_status != "verified":
        raise IllegalTransitionError(
            "Bank change request requires a verified verification session.",
            details={"reason": "verification_required"},
        )
    if approval_status != "approved":
        raise IllegalTransitionError(
            "Bank change request requires an approved M8 approval.",
            details={"reason": "approval_required"},
        )
    if actor_user_id and requested_by and actor_user_id == requested_by:
        raise ForbiddenError(
            "Segregation of duties: requester cannot apply their own bank change.",
            details={"reason": "sod_cannot_apply_own_request"},
        )
