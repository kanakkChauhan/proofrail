"""Unit tests for the integer-paise Money value object."""

from decimal import Decimal
from typing import cast

import pytest

from app.domain.errors import ErrorCode, ValidationError
from app.domain.money import Money


def test_money_integer_arithmetic_and_ordering() -> None:
    """Addition, subtraction, negation, abs, and ordering work on integer paise."""
    a = Money(10_000)
    b = Money(2_500)
    assert a + b == Money(12_500)
    assert a - b == Money(7_500)
    assert -a == Money(-10_000)
    assert abs(-a) == a
    assert b < a
    assert b <= a
    assert a > b
    assert a >= b


def test_money_rejects_bool_and_float() -> None:
    """Money constructor, from_rupees, and apply_bps reject bool and float."""
    with pytest.raises(ValidationError) as exc_bool:
        Money(True)
    assert exc_bool.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(ValidationError):
        Money(cast(int, 10.5))

    with pytest.raises(ValidationError):
        Money.from_rupees(True)

    with pytest.raises(ValidationError):
        Money.from_rupees(cast(Decimal, 10.5))

    with pytest.raises(ValidationError):
        Money(10_000).apply_bps(True)

    with pytest.raises(ValidationError):
        Money(10_000).apply_bps(cast(int, 18.0))


def test_money_currency_validation_and_mismatch() -> None:
    """Currency must be 3 uppercase ASCII letters and mismatches raise ValidationError."""
    assert Money(100, "USD").currency == "USD"
    for bad in ("IN", "IN1", "inr", "RUPEE", ""):
        with pytest.raises(ValidationError):
            Money(100, bad)

    inr = Money(100, "INR")
    usd = Money(100, "USD")
    with pytest.raises(ValidationError):
        _ = inr + usd
    with pytest.raises(ValidationError):
        _ = inr - usd
    with pytest.raises(ValidationError):
        _ = inr < usd


def test_from_rupees_rounding_and_invalid_inputs() -> None:
    """from_rupees uses Decimal ROUND_HALF_UP and rejects non-finite or bad strings."""
    assert Money.from_rupees("123.455") == Money(12_346)
    assert Money.from_rupees("-123.455") == Money(-12_346)
    assert Money.from_rupees(Decimal("0.005")) == Money(1)
    assert Money.from_rupees(42) == Money(4_200)

    for bad_str in ("", "   ", "abc", "NaN", "Infinity"):
        with pytest.raises(ValidationError):
            Money.from_rupees(bad_str)


def test_apply_bps_half_up_rounding() -> None:
    """apply_bps uses exact Decimal ROUND_HALF_UP without floats."""
    # 101 paise * 500 bps (5%) = 5.05 paise -> 5 paise
    assert Money(101).apply_bps(500) == Money(5)
    # 110 paise * 500 bps (5%) = 5.50 paise -> 6 paise (ROUND_HALF_UP)
    assert Money(110).apply_bps(500) == Money(6)
    # 100_000 paise * 1800 bps (18% GST) = 18_000 paise
    assert Money(100_000).apply_bps(1800) == Money(18_000)


def test_format_inr_indian_grouping() -> None:
    """format_inr applies Indian 2-2-3 digit grouping with optional rupee symbol."""
    assert Money(0).format_inr() == "₹0.00"
    assert Money(5).format_inr() == "₹0.05"
    assert Money(99_999).format_inr() == "₹999.99"
    assert Money(100_000).format_inr() == "₹1,000.00"
    assert Money(123_456_789).format_inr() == "₹12,34,567.89"
    assert Money(-123_456_789).format_inr() == "-₹12,34,567.89"
    assert Money(123_456_789).format_inr(symbol=False) == "12,34,567.89"
    assert Money(-123_456_789).format_inr(symbol=False) == "-12,34,567.89"


def test_format_inr_rejects_non_inr() -> None:
    """format_inr rejects non-INR currencies."""
    with pytest.raises(ValidationError):
        Money(100, "USD").format_inr()
