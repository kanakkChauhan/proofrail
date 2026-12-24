"""Unit tests for M12 vendor master and pre-registered contact domain rules."""

import pytest

from app.domain.errors import IllegalTransitionError, ValidationError
from app.domain.vendors import (
    normalize_contact_payload,
    normalize_vendor_code,
    validate_contact_status_transition,
    validate_vendor_status_transition,
)


def test_vendor_code_and_status_transitions() -> None:
    assert normalize_vendor_code("  vnd_01-ab ") == "VND_01-AB"
    with pytest.raises(ValidationError):
        normalize_vendor_code("x")
    with pytest.raises(ValidationError):
        normalize_vendor_code("bad code!")

    validate_vendor_status_transition(current_status="active", target_status="on_hold")
    validate_vendor_status_transition(current_status="on_hold", target_status="blocked")
    with pytest.raises(IllegalTransitionError):
        validate_vendor_status_transition(current_status="active", target_status="active")
    with pytest.raises(ValidationError):
        validate_vendor_status_transition(current_status="active", target_status="deleted")


def test_contact_normalization_and_lifecycle_transitions() -> None:
    kind, val, via = normalize_contact_payload(
        kind="phone", value="+91 98765-43210", registered_via="onboarding"
    )
    assert (kind, val, via) == ("phone", "+919876543210", "onboarding")

    kind_e, val_e, via_e = normalize_contact_payload(
        kind="email", value="  Finance@Vendor.Example  ", registered_via="verified_change"
    )
    assert (kind_e, val_e, via_e) == ("email", "finance@vendor.example", "verified_change")

    with pytest.raises(ValidationError):
        normalize_contact_payload(kind="phone", value="123", registered_via="onboarding")
    with pytest.raises(ValidationError):
        normalize_contact_payload(kind="email", value="not-an-email", registered_via="onboarding")

    validate_contact_status_transition(current_status="active", target_status="frozen")
    validate_contact_status_transition(current_status="frozen", target_status="active")
    validate_contact_status_transition(current_status="active", target_status="superseded")
    with pytest.raises(IllegalTransitionError):
        validate_contact_status_transition(current_status="superseded", target_status="active")
    with pytest.raises(IllegalTransitionError):
        validate_contact_status_transition(current_status="frozen", target_status="frozen")
