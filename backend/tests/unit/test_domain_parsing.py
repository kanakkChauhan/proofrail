"""Table-driven tests for invoice text parsers."""

from datetime import date
from decimal import Decimal

import pytest

from app.domain.errors import ValidationError
from app.domain.parsing import (
    fiscal_year_for,
    normalize_invoice_number,
    parse_amount,
    parse_date,
    parse_quantity,
    parse_rate_bp,
    parse_unit_price,
)


@pytest.mark.parametrize(
    ("raw", "paise"),
    [
        ("₹1,23,456.00", 12_345_600),
        ("Rs. 1,000", 100_000),
        ("INR 99.5", 9_950),
        ("1,000.00/-", 100_000),
        ("12,34,567.89", 123_456_789),
        ("-50.25", -5_025),
        ("1.250", 125),
        ("  0  ", 0),
    ],
)
def test_parse_amount_accepts_printed_forms(raw: str, paise: int) -> None:
    assert parse_amount(raw, field="x").amount_paise == paise


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("", "empty_or_too_long"),
        ("abc", "invalid_number"),
        ("1.000,00", "ambiguous_separators"),
        ("1.234", "too_many_decimals"),
        ("1,00.5.0", "invalid_number"),
        ("1" * 41, "empty_or_too_long"),
    ],
)
def test_parse_amount_rejects_bad_text_without_echoing_it(raw: str, reason: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        parse_amount(raw, field="grand_total")
    assert excinfo.value.details == {"field": "grand_total", "reason": reason}


def test_parse_unit_price_keeps_four_decimals_exactly() -> None:
    assert parse_unit_price("12.5075", field="x") == Decimal("12.5075")
    with pytest.raises(ValidationError):
        parse_unit_price("12.50755", field="x")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("10 Nos", "10"), ("2.5kg", "2.5"), ("1,000 pcs", "1000"), ("7", "7"), ("3.125 m", "3.125")],
)
def test_parse_quantity_ignores_a_trailing_unit(raw: str, expected: str) -> None:
    assert parse_quantity(raw, field="qty") == Decimal(expected)


@pytest.mark.parametrize("raw", ["abc", "", "1.2345", "nos 10"])
def test_parse_quantity_rejects_bad_text(raw: str) -> None:
    with pytest.raises(ValidationError):
        parse_quantity(raw, field="qty")


@pytest.mark.parametrize(
    ("raw", "bp"),
    [("18%", 1800), ("18 %", 1800), ("9", 900), ("2.5%", 250), ("0", 0), ("0.25%", 25)],
)
def test_parse_rate_bp(raw: str, bp: int) -> None:
    assert parse_rate_bp(raw, field="tax_rate") == bp


@pytest.mark.parametrize("raw", ["abc", "18.123%", "150%", "", "-5%"])
def test_parse_rate_bp_rejects(raw: str) -> None:
    with pytest.raises(ValidationError):
        parse_rate_bp(raw, field="tax_rate")


@pytest.mark.parametrize(
    "raw",
    [
        "12/12/2026",
        "12-12-2026",
        "12.12.2026",
        "2026-12-12",
        "12 Dec 2026",
        "12 December 2026",
        "12-Dec-2026",
        "Dec 12, 2026",
        "December 12, 2026",
        "  12   dec   2026 ",
    ],
)
def test_parse_date_accepted_formats(raw: str) -> None:
    assert parse_date(raw, field="invoice_date") == date(2026, 12, 12)


def test_parse_date_is_day_first() -> None:
    assert parse_date("03/04/2026", field="d") == date(2026, 4, 3)


@pytest.mark.parametrize("raw", ["32/12/2026", "12/12/26", "not a date", "", "12/13/2026x"])
def test_parse_date_rejects(raw: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        parse_date(raw, field="invoice_date")
    assert excinfo.value.details["reason"] == "invalid_date"


def test_parse_date_rejects_implausible_years() -> None:
    with pytest.raises(ValidationError) as excinfo:
        parse_date("01/01/1985", field="d")
    assert excinfo.value.details["reason"] == "year_out_of_range"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("INV-2026/001", "INV2026001"), (" inv 2026 001 ", "INV2026001"), ("A.1_b", "A1B")],
)
def test_normalize_invoice_number(raw: str, expected: str) -> None:
    assert normalize_invoice_number(raw) == expected


@pytest.mark.parametrize("raw", ["", "---", "x" * 65])
def test_normalize_invoice_number_rejects(raw: str) -> None:
    with pytest.raises(ValidationError):
        normalize_invoice_number(raw)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (date(2026, 3, 31), "2025-26"),
        (date(2026, 4, 1), "2026-27"),
        (date(2026, 12, 16), "2026-27"),
        (date(2099, 4, 1), "2099-00"),
    ],
)
def test_fiscal_year_for(value: date, expected: str) -> None:
    assert fiscal_year_for(value) == expected
