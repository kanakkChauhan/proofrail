"""Pure domain state machine and guards for M10 vendor bank-change verification."""

from datetime import datetime

from app.domain.errors import ForbiddenError, IllegalTransitionError, ValidationError

TERMINAL_BANK_CHANGE_STATES = frozenset({"APPLIED", "REJECTED", "CANCELLED", "EXPIRED"})
VERIFIABLE_BANK_CHANGE_STATES = frozenset({"SUBMITTED", "PRECHECK_OK", "VERIFYING"})


def expected_contact_kind(channel: str) -> str:
    """Map verification channel to required pre-registered vendor_contacts.kind."""
    if channel in ("phone_callback", "dtmf_pin"):
        return "phone"
    if channel == "email_otp":
        return "email"
    raise ValidationError(f"Unsupported verification channel: {channel}")


def validate_bank_change_payload(*, ifsc: str, account_last4: str) -> tuple[str, str]:
    """Normalize and validate IFSC (11 chars) and account last4 (4 digits)."""
    norm_ifsc = ifsc.strip().upper()
    norm_last4 = account_last4.strip()
    if len(norm_ifsc) != 11 or not norm_ifsc.isalnum():
        raise ValidationError("IFSC must be an 11-character alphanumeric code.")
    if len(norm_last4) != 4 or not norm_last4.isdigit():
        raise ValidationError("Account last4 must be 4 digits.")
    return norm_ifsc, norm_last4


def validate_start_verification(
    *,
    bcr_state: str,
    contact_registered_active: bool,
) -> None:
    """Fail closed if bank-change state is not verifiable or contact is not pre-registered."""
    if bcr_state not in VERIFIABLE_BANK_CHANGE_STATES:
        raise IllegalTransitionError(
            f"Cannot start verification from bank-change state {bcr_state}.",
            details={"reason": "invalid_verify_state", "state": bcr_state},
        )
    if not contact_registered_active:
        raise IllegalTransitionError(
            "Verification target must match an active pre-registered vendor contact.",
            details={"reason": "unregistered_vendor_contact"},
        )


def validate_verification_challenge(
    *,
    session_status: str,
    attempts: int,
    max_attempts: int,
    expires_at: datetime,
    now: datetime,
    code_matches: bool,
) -> str:
    """Return 'verified', 'pending' (retryable), or 'failed' (attempts exhausted)."""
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
    if code_matches:
        return "verified"
    return "failed" if (attempts + 1) >= max_attempts else "pending"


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


def validate_reject_or_cancel(*, state: str, target_state: str) -> None:
    """Allow REJECTED, FRAUD_REVIEW, or CANCELLED only from non-terminal states."""
    if state in TERMINAL_BANK_CHANGE_STATES:
        raise IllegalTransitionError(
            f"Bank change request is already in terminal state {state}.",
            details={"reason": "already_terminal", "state": state},
        )
    if target_state not in ("REJECTED", "FRAUD_REVIEW", "CANCELLED"):
        raise ValidationError(f"Invalid termination target state: {target_state}")
