"""Table-driven tests for invoice interpretation and validation."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.domain.extraction import RawInvoice
from app.domain.invoice import (
    InvoiceData,
    Issue,
    LineData,
    ValidationContext,
    interpret,
    validate_invoice,
)
from app.domain.money import Money

LINE = LineData(
    line_no=1,
    description="Widget",
    hsn_sac="8471",
    qty=Decimal("10"),
    unit_price=Decimal("1000.00"),
    taxable=Money(1_000_000),
    tax_rate_bp=1800,
)
BASE = InvoiceData(
    vendor_name="Acme Traders Pvt Ltd",
    vendor_gstin="27AAPFU0939F1ZV",
    invoice_number="INV-2026-001",
    invoice_date=date(2026, 12, 1),
    due_date=date(2026, 12, 31),
    po_number=None,
    currency="INR",
    taxable_total=Money(1_000_000),
    cgst=Money(90_000),
    sgst=Money(90_000),
    igst=Money(0),
    grand_total=Money(1_180_000),
    payee_account_number="123456789012",
    payee_ifsc="HDFC0001234",
    lines=(LINE,),
)
CTX = ValidationContext(today=date(2026, 12, 16), buyer_state_code="27", vendor_state_code="27")


def codes(issues: list[Issue]) -> set[str]:
    return {i.code for i in issues}


def test_a_consistent_invoice_has_no_issues() -> None:
    assert validate_invoice(BASE, CTX) == []


def test_grand_total_tolerance_boundary() -> None:
    assert validate_invoice(replace(BASE, grand_total=Money(1_180_100)), CTX) == []
    issues = validate_invoice(replace(BASE, grand_total=Money(1_180_101)), CTX)
    assert codes(issues) == {"grand_total_mismatch"}
    assert issues[0].details == {"difference_paise": 101}


def test_line_arithmetic_mismatch_names_the_line() -> None:
    bad_line = replace(LINE, taxable=Money(1_000_005))
    issues = validate_invoice(replace(BASE, lines=(bad_line,)), CTX)
    assert codes(issues) == {"line_arithmetic_mismatch"}
    assert issues[0].details == {"line_no": 1, "difference_paise": 5}


def test_taxable_total_must_match_the_lines() -> None:
    issues = validate_invoice(replace(BASE, taxable_total=Money(1_000_500)), CTX)
    assert "taxable_total_mismatch" in codes(issues)


def test_tax_total_must_match_line_rates() -> None:
    wrong_rate = replace(LINE, tax_rate_bp=1200)
    issues = validate_invoice(replace(BASE, lines=(wrong_rate,)), CTX)
    assert codes(issues) == {"tax_total_mismatch"}
    assert issues[0].details == {"difference_paise": 60_000}


def test_igst_on_an_intra_state_invoice() -> None:
    data = replace(BASE, cgst=Money(0), sgst=Money(0), igst=Money(180_000))
    issues = validate_invoice(data, CTX)
    assert codes(issues) == {"tax_structure_mismatch"}
    assert issues[0].details == {"reason": "igst_on_intra_state"}


def test_cgst_sgst_on_an_inter_state_invoice_and_igst_is_fine_there() -> None:
    inter = replace(CTX, buyer_state_code="29")
    issues = validate_invoice(BASE, inter)
    assert issues[0].details == {"reason": "cgst_sgst_on_inter_state"}
    with_igst = replace(BASE, cgst=Money(0), sgst=Money(0), igst=Money(180_000))
    assert validate_invoice(with_igst, inter) == []


def test_unequal_cgst_and_sgst_and_mixed_types() -> None:
    unequal = replace(BASE, cgst=Money(100_000), sgst=Money(80_000))
    assert validate_invoice(unequal, CTX)[0].details == {"reason": "cgst_sgst_unequal"}
    mixed = replace(BASE, cgst=Money(90_000), sgst=Money(0), igst=Money(90_000))
    unknown_states = ValidationContext(today=date(2026, 12, 16))
    assert validate_invoice(mixed, unknown_states)[0].details == {"reason": "mixed_tax_types"}


@pytest.mark.parametrize("field", ["invoice_number", "invoice_date", "grand_total"])
def test_missing_required_fields(field: str) -> None:
    overrides: dict[str, Any] = {field: None}
    issues = validate_invoice(replace(BASE, **overrides), CTX)
    assert ("missing_required_field", field) in {(i.code, i.field) for i in issues}


def test_missing_vendor_identity_and_lines() -> None:
    data = replace(BASE, vendor_name=None, vendor_gstin=None, lines=())
    fields = {i.field for i in validate_invoice(data, CTX) if i.code == "missing_required_field"}
    assert fields == {"vendor", "lines"}


def test_bad_gstin_checksum_never_echoes_the_identifier() -> None:
    issues = validate_invoice(replace(BASE, vendor_gstin="27AAPFU0939F1ZX"), CTX)
    assert codes(issues) == {"gstin_bad_checksum"}
    assert "27AAPFU0939F1ZX" not in str(issues[0].details)


def test_gstin_state_must_match_the_vendor_master() -> None:
    ctx = ValidationContext(today=date(2026, 12, 16), vendor_state_code="29")
    assert codes(validate_invoice(BASE, ctx)) == {"gstin_state_mismatch"}


def test_bank_details_are_validated_without_echoing_them() -> None:
    data = replace(BASE, payee_ifsc="HDFC1234567", payee_account_number="12AB")
    issues = validate_invoice(data, CTX)
    assert codes(issues) == {"ifsc_invalid", "bank_account_invalid"}
    assert "12AB" not in str([i.details for i in issues])
    one_sided = validate_invoice(replace(BASE, payee_ifsc=None), CTX)
    assert [(i.code, i.severity) for i in one_sided] == [("incomplete_bank_details", "warning")]


def test_date_rules() -> None:
    early_due = validate_invoice(replace(BASE, due_date=date(2026, 11, 1)), CTX)
    assert codes(early_due) == {"due_before_invoice"}
    future = validate_invoice(replace(BASE, invoice_date=date(2026, 12, 20)), CTX)
    assert [(i.code, i.severity) for i in future] == [("future_invoice_date", "warning")]
    assert validate_invoice(replace(BASE, invoice_date=date(2026, 12, 17)), CTX) == []


def test_negative_amounts_and_non_inr_currency() -> None:
    issues = validate_invoice(replace(BASE, grand_total=Money(-5), currency="USD"), CTX)
    assert {"negative_amount", "unsupported_currency", "grand_total_mismatch"} <= codes(issues)


def test_interpret_parses_a_clean_transcription() -> None:
    raw = RawInvoice(
        header={
            "vendor_gstin": " 27aapfu0939f1zv ",
            "invoice_number": "INV-1",
            "invoice_date": "01/12/2026",
            "currency": "₹",
            "grand_total": "₹11,800.00",
            "payee_account_number": "1234 5678 9012",
        },
        lines=(
            {
                "description": "Widget",
                "hsn_sac": "8471",
                "qty": "10 Nos",
                "unit_price": "1,000.00",
                "taxable_amount": "10,000.00",
                "tax_rate": "18%",
            },
        ),
    )
    data, issues = interpret(raw)
    assert issues == []
    assert data.vendor_gstin == "27AAPFU0939F1ZV"
    assert data.invoice_date == date(2026, 12, 1)
    assert data.currency == "INR"
    assert data.grand_total == Money(1_180_000)
    assert data.payee_account_number == "123456789012"
    assert data.lines[0] == LINE


def test_interpret_turns_unparseable_values_into_issues_without_the_text() -> None:
    raw = RawInvoice(
        header={"invoice_date": "someday", "grand_total": "1.000,00", "currency": "??"},
        lines=({"qty": "many", "tax_rate": "18.123%"},),
    )
    data, issues = interpret(raw)
    assert (data.invoice_date, data.grand_total, data.currency) == (None, None, None)
    assert data.lines[0].qty is None
    assert all(i.code == "unparseable_field" for i in issues)
    assert {i.field for i in issues} == {
        "invoice_date",
        "grand_total",
        "currency",
        "qty",
        "tax_rate",
    }
    assert "someday" not in str([i.details for i in issues])
    line_issues = [i for i in issues if i.field in {"qty", "tax_rate"}]
    assert all(i.details["line_no"] == 1 for i in line_issues)
