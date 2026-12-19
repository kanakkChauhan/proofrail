"""Tests for risk-tier rules."""

from app.domain.anchoring import AnchorStatus
from app.domain.invoice import Issue, Severity
from app.domain.risk import assess_risk


def issue(code: str, severity: Severity = "error") -> Issue:
    return Issue(code, severity, "x", {})


def test_clean_extraction_is_auto_even_with_ambiguous_amounts() -> None:
    status: dict[str, AnchorStatus] = {"invoice_number": "anchored", "grand_total": "ambiguous"}
    result = assess_risk(anchor_status=status, issues=[], duplicate=False)
    assert (result.tier, result.reasons) == ("AUTO", ())


def test_a_warning_alone_requires_review() -> None:
    result = assess_risk(
        anchor_status={},
        issues=[issue("unsupported_currency", "warning")],
        duplicate=False,
    )
    assert (result.tier, result.reasons) == ("REVIEW", ("unsupported_currency",))


def test_unanchored_critical_field_requires_review_but_other_fields_do_not() -> None:
    critical = assess_risk(anchor_status={"grand_total": "unanchored"}, issues=[], duplicate=False)
    assert (critical.tier, critical.reasons) == ("REVIEW", ("unanchored:grand_total",))
    other = assess_risk(anchor_status={"vendor_name": "unanchored"}, issues=[], duplicate=False)
    assert other.tier == "AUTO"


def test_ambiguity_matters_for_identifiers() -> None:
    result = assess_risk(
        anchor_status={"invoice_number": "ambiguous"},
        issues=[],
        duplicate=False,
    )
    assert result.reasons == ("ambiguous:invoice_number",)


def test_duplicate_and_unusable_bank_details_block() -> None:
    dup = assess_risk(anchor_status={}, issues=[], duplicate=True)
    assert (dup.tier, dup.reasons) == ("BLOCK", ("duplicate_invoice",))
    result = assess_risk(
        anchor_status={"payee_ifsc": "unanchored"},
        issues=[issue("ifsc_invalid"), issue("line_arithmetic_mismatch"), issue("ifsc_invalid")],
        duplicate=False,
    )
    assert result.tier == "BLOCK"
    assert result.reasons == ("ifsc_invalid", "line_arithmetic_mismatch", "unanchored:payee_ifsc")


def test_an_inactive_vendor_blocks() -> None:
    result = assess_risk(anchor_status={}, issues=[issue("vendor_not_active")], duplicate=False)
    assert result.tier == "BLOCK"
