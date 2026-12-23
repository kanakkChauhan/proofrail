"""Unit tests for M10 bank-change validation, pre-registered contacts, verification, and apply."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.bank_change import (
    expected_contact_kind,
    validate_apply_bank_change,
    validate_bank_change_payload,
    validate_reject_or_cancel,
    validate_start_verification,
    validate_verification_challenge,
)
from app.domain.errors import ForbiddenError, IllegalTransitionError, ValidationError


def test_validate_bank_change_payload_and_contact_kind() -> None:
    ifsc, last4 = validate_bank_change_payload(ifsc="hdfc0001234", account_last4="9876")
    assert ifsc == "HDFC0001234"
    assert last4 == "9876"
    assert expected_contact_kind("phone_callback") == "phone"
    assert expected_contact_kind("email_otp") == "email"

    with pytest.raises(ValidationError):
        validate_bank_change_payload(ifsc="SHORT", account_last4="9876")
    with pytest.raises(IllegalTransitionError):
        validate_start_verification(bcr_state="SUBMITTED", contact_registered_active=False)


def test_verification_challenge_retries_and_apply_guards() -> None:
    now = datetime(2026, 12, 23, tzinfo=UTC)
    assert (
        validate_verification_challenge(
            session_status="pending",
            attempts=0,
            max_attempts=3,
            expires_at=now + timedelta(minutes=5),
            now=now,
            code_matches=False,
        )
        == "pending"
    )
    assert (
        validate_verification_challenge(
            session_status="pending",
            attempts=2,
            max_attempts=3,
            expires_at=now + timedelta(minutes=5),
            now=now,
            code_matches=False,
        )
        == "failed"
    )
    assert (
        validate_verification_challenge(
            session_status="pending",
            attempts=1,
            max_attempts=3,
            expires_at=now + timedelta(minutes=5),
            now=now,
            code_matches=True,
        )
        == "verified"
    )

    with pytest.raises(IllegalTransitionError):
        validate_verification_challenge(
            session_status="pending",
            attempts=0,
            max_attempts=3,
            expires_at=now - timedelta(seconds=1),
            now=now,
            code_matches=True,
        )

    requester = str(uuid4())
    with pytest.raises(ForbiddenError):
        validate_apply_bank_change(
            state="VERIFIED_CALLBACK",
            verification_status="verified",
            approval_status="approved",
            actor_user_id=requester,
            requested_by=requester,
        )

    with pytest.raises(IllegalTransitionError):
        validate_reject_or_cancel(state="APPLIED", target_state="REJECTED")
