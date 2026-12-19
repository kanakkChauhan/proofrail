"""GSTIN check-character tests. 27AAPFU0939F1ZV is a published valid example;
27AACCM9910C1ZN was derived by hand with the same algorithm."""

import pytest

from app.domain.errors import ValidationError
from app.domain.indian_ids import gstin_check_char, validate_gstin

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@pytest.mark.parametrize("gstin", ["27AAPFU0939F1ZV", "27AACCM9910C1ZN"])
def test_known_valid_gstins(gstin: str) -> None:
    assert validate_gstin(gstin) == gstin


def test_normalises_case_and_spaces() -> None:
    assert validate_gstin(" 27aapfu0939f1zv ") == "27AAPFU0939F1ZV"


@pytest.mark.parametrize("gstin", ["27AAPFU0939F1ZX", "27AACCM9910C1Z5"])
def test_wrong_check_character_is_rejected(gstin: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        validate_gstin(gstin)
    assert excinfo.value.details["reason"] == "bad_checksum"
    assert gstin not in str(excinfo.value.details)


def test_structure_errors_pass_through() -> None:
    with pytest.raises(ValidationError) as short:
        validate_gstin("27AAPFU0939F1Z")
    assert short.value.details["reason"] == "invalid_length"
    with pytest.raises(ValidationError) as marker:
        validate_gstin("27AAPFU0939F1AV")
    assert marker.value.details["reason"] == "invalid_z_marker"


def test_check_char_of_a_known_prefix() -> None:
    assert gstin_check_char("27AAPFU0939F1Z") == "V"


@pytest.mark.parametrize("prefix", ["27AAPFU0939F1Z", "29ABCDE1234F1Z", "07AAACB1234C1Z"])
def test_prefix_plus_check_char_always_validates(prefix: str) -> None:
    full = prefix + gstin_check_char(prefix)
    assert validate_gstin(full) == full


def test_every_single_character_substitution_changes_the_check_char() -> None:
    base = "27AAPFU0939F1Z"
    expected = gstin_check_char(base)
    for position in range(len(base)):
        for replacement in ALPHABET:
            if replacement == base[position]:
                continue
            mutated = base[:position] + replacement + base[position + 1 :]
            assert gstin_check_char(mutated) != expected


@pytest.mark.parametrize("bad", ["", "27AAPFU0939F1", "27AAPFU0939F1ZZ", "27AAPFU0939F1!"])
def test_prefix_must_be_14_alphanumerics(bad: str) -> None:
    with pytest.raises(ValidationError):
        gstin_check_char(bad)
