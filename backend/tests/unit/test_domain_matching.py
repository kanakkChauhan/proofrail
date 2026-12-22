"""Tests for three-way matching foundations."""

from dataclasses import replace
from decimal import Decimal

from app.domain.invoice import LineData
from app.domain.matching import (
    PoLineRef,
    decide_match_status,
    propose_mapping,
    three_way_issues,
)
from app.domain.money import Money

PO = (
    PoLineRef(1, "W-1", "Widget", Decimal("10"), 100_000, 1800),
    PoLineRef(2, None, "Gadget", Decimal("5"), 50_000, 1800),
)
WIDGET = LineData(1, "widget ", None, Decimal("10"), Decimal("1000.00"), Money(1_000_000), 1800)
GADGET = LineData(2, "Gadget", None, Decimal("5"), Decimal("500.00"), Money(250_000), 1800)


def codes(lines: tuple[LineData, ...], received: dict[int, Decimal]) -> set[str]:
    mapping = propose_mapping(lines, PO)
    return {i.code for i in three_way_issues(lines, PO, received, mapping)}


def test_mapping_is_exact_unique_and_ignores_case_and_spacing() -> None:
    assert propose_mapping((WIDGET, GADGET), PO) == {1: 1, 2: 2}
    twin = replace(WIDGET, line_no=3)
    assert propose_mapping((WIDGET, twin), PO) == {1: 1}
    unknown = replace(WIDGET, line_no=4, description="Something else")
    assert propose_mapping((unknown,), PO) == {}
    by_code = replace(WIDGET, description="w-1")
    assert propose_mapping((by_code,), PO) == {1: 1}


def test_a_matching_invoice_has_no_issues() -> None:
    received = {1: Decimal("10"), 2: Decimal("5")}
    assert codes((WIDGET, GADGET), received) == set()


def test_unmapped_lines_warn() -> None:
    unknown = replace(WIDGET, description="Something else")
    assert codes((unknown,), {}) == {"unmapped_line"}


def test_price_rate_and_quantity_mismatches() -> None:
    received = {1: Decimal("10")}
    pricey = replace(WIDGET, unit_price=Decimal("1000.50"))
    assert codes((pricey,), received) == {"price_mismatch"}
    odd_rate = replace(WIDGET, tax_rate_bp=1200)
    assert codes((odd_rate,), received) == {"tax_rate_mismatch"}
    too_many = replace(WIDGET, qty=Decimal("11"))
    assert codes((too_many,), {1: Decimal("11")}) == {"qty_exceeds_po"}
    assert codes((WIDGET,), {}) == {"qty_exceeds_received"}


def test_decide_match_status_gates_ready_for_payment_on_auto_and_zero_issues() -> None:
    ok = decide_match_status([], has_po=True, has_lines=True, risk_tier="AUTO")
    assert ok.status == "READY_FOR_PAYMENT"
    assert ok.issue_codes == ()

    review = decide_match_status([], has_po=True, has_lines=True, risk_tier="REVIEW")
    assert review.status == "EXTRACTION_REVIEW"
    assert review.issue_codes == ("risk_not_auto",)

    unknown = decide_match_status([], has_po=True, has_lines=True, risk_tier="UNKNOWN")
    assert unknown.status == "EXTRACTION_REVIEW"

    no_po = decide_match_status([], has_po=False, has_lines=True, risk_tier="AUTO")
    assert no_po.status == "EXCEPTION"
    assert "po_missing" in no_po.issue_codes

    no_lines = decide_match_status([], has_po=True, has_lines=False, risk_tier="AUTO")
    assert no_lines.status == "EXCEPTION"
    assert "no_invoice_lines" in no_lines.issue_codes

    received = {1: Decimal("10")}
    issues = three_way_issues(
        (replace(WIDGET, unit_price=Decimal("1000.50")),),
        PO,
        received,
        {1: 1},
    )
    mismatch = decide_match_status(issues, has_po=True, has_lines=True, risk_tier="AUTO")
    assert mismatch.status == "EXCEPTION"
    assert mismatch.issue_codes == ("price_mismatch",)
