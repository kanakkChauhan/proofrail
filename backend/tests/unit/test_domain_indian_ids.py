"""Unit tests for Indian business identifier validators."""

import pytest

from app.domain.errors import ValidationError
from app.domain.indian_ids import (
    validate_bank_account_number,
    validate_gstin_structure,
    validate_ifsc,
    validate_pan,
)


def test_validate_pan_normalizes_and_rejects_invalid() -> None:
    """PAN validator accepts 10-char format (any 4th letter) and leaks no raw input."""
    assert validate_pan("  aabcu9603r ") == "AABCU9603R"
    assert validate_pan("AAAZU9603R") == "AAAZU9603R"

    bad = "BADPAN1234"
    with pytest.raises(ValidationError) as exc_info:
        validate_pan(bad)
    assert bad not in exc_info.value.message
    assert bad not in str(exc_info.value.details)


def test_validate_ifsc_normalizes_and_rejects_invalid() -> None:
    """IFSC validator accepts ^[A-Z]{4}0[A-Z0-9]{6}$ after uppercasing."""
    assert validate_ifsc(" hdfc0001234 ") == "HDFC0001234"
    assert validate_ifsc("SBIN0AB1234") == "SBIN0AB1234"

    bad = "HDFC1001234"
    with pytest.raises(ValidationError) as exc_info:
        validate_ifsc(bad)
    assert bad not in exc_info.value.message
    assert bad not in str(exc_info.value.details)


def test_validate_gstin_structure_accepts_valid_and_rejects_malformed() -> None:
    """GSTIN M1 validator checks 15-char structure and provisional state codes only."""
    assert validate_gstin_structure(" 27aabcu9603r1zm ") == "27AABCU9603R1ZM"
    assert validate_gstin_structure("97AABCU9603R1Z5") == "97AABCU9603R1Z5"
    assert validate_gstin_structure("99AABCU9603R1Z0") == "99AABCU9603R1Z0"

    # Bad length
    with pytest.raises(ValidationError) as exc_len:
        validate_gstin_structure("27AABCU9603R1Z")
    assert exc_len.value.details["reason"] == "invalid_length"

    # Bad 14th char (must be Z)
    with pytest.raises(ValidationError) as exc_z:
        validate_gstin_structure("27AABCU9603R1XM")
    assert exc_z.value.details["reason"] == "invalid_z_marker"

    # Bad state code (00 or 98)
    with pytest.raises(ValidationError) as exc_state:
        validate_gstin_structure("00AABCU9603R1ZM")
    assert exc_state.value.details["reason"] == "invalid_state_code"

    # Bad PAN block inside GSTIN
    bad_gstin = "27123459603R1ZM"
    with pytest.raises(ValidationError) as exc_struct:
        validate_gstin_structure(bad_gstin)
    assert exc_struct.value.details["reason"] == "invalid_structure"
    assert bad_gstin not in exc_struct.value.message
    assert bad_gstin not in str(exc_struct.value.details)


def test_validate_bank_account_number_bounds_and_redaction() -> None:
    """Bank account validator enforces ASCII digits, bounds, and never leaks digits."""
    assert validate_bank_account_number(" 123456789 ") == "123456789"
    assert validate_bank_account_number("123456789012345678") == "123456789012345678"
    assert validate_bank_account_number("123456", min_len=6, max_len=10) == "123456"

    short_acct = "12345678"
    with pytest.raises(ValidationError) as exc_short:
        validate_bank_account_number(short_acct)
    assert exc_short.value.details["reason"] == "length_out_of_range"
    assert short_acct not in exc_short.value.message
    assert short_acct not in str(exc_short.value.details)

    alpha_acct = "12345ABCD"
    with pytest.raises(ValidationError) as exc_alpha:
        validate_bank_account_number(alpha_acct)
    assert exc_alpha.value.details["reason"] == "non_digit_characters"
    assert alpha_acct not in exc_alpha.value.message
    assert alpha_acct not in str(exc_alpha.value.details)


def test_validate_bank_account_number_rejects_bad_bounds() -> None:
    """Invalid min_len/max_len bounds raise ValidationError."""
    with pytest.raises(ValidationError):
        validate_bank_account_number("123456789", min_len=10, max_len=9)
    with pytest.raises(ValidationError):
        validate_bank_account_number("123456789", min_len=0, max_len=18)


def test_validate_bank_account_rejects_non_ascii_digits() -> None:
    """Unicode non-ASCII numerals (e.g. Devanagari digits) are rejected."""
    with pytest.raises(ValidationError) as exc_info:
        validate_bank_account_number("१२३४५६७८९०")
    assert exc_info.value.details["reason"] == "non_digit_characters"
