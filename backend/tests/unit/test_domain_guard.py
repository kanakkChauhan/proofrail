"""The guard advances only invoices whose required claims are valid and properly anchored."""

import pytest

from app.domain.guard import REQUIRED_FIELDS, ClaimView, Verdict, decide


def claim(
    field: str, status: str = "valid", anchor: str = "anchored", line: int | None = None
) -> ClaimView:
    return ClaimView(field, line, status, anchor)


def full() -> list[ClaimView]:
    return [claim(name) for name in sorted(REQUIRED_FIELDS)]


def test_a_complete_anchored_invoice_advances() -> None:
    decision = decide(full(), risk_tier="AUTO")
    assert (decision.verdict, decision.reasons) == (Verdict.ADVANCE, ())


def test_ambiguous_amounts_are_acceptable_but_ambiguous_identifiers_are_not() -> None:
    amounts = [
        claim(n, anchor="ambiguous" if n == "grand_total" else "anchored")
        for n in sorted(REQUIRED_FIELDS)
    ]
    assert decide(amounts, risk_tier="AUTO").verdict is Verdict.ADVANCE
    ids = [
        claim(n, anchor="ambiguous" if n == "invoice_number" else "anchored")
        for n in sorted(REQUIRED_FIELDS)
    ]
    decision = decide(ids, risk_tier="AUTO")
    assert decision.verdict is Verdict.REVIEW
    assert decision.reasons == ("unanchored:invoice_number",)


@pytest.mark.parametrize("missing", sorted(REQUIRED_FIELDS))
def test_every_required_field_is_needed_to_advance(missing: str) -> None:
    claims = [c for c in full() if c.field != missing]
    decision = decide(claims, risk_tier="AUTO")
    assert decision.verdict is Verdict.REVIEW
    assert decision.reasons == (f"missing_claim:{missing}",)


def test_an_invalidated_claim_counts_as_stale_not_as_evidence() -> None:
    claims = [
        claim(n, status="invalidated" if n == "vendor_gstin" else "valid")
        for n in sorted(REQUIRED_FIELDS)
    ]
    decision = decide(claims, risk_tier="AUTO")
    assert decision.verdict is Verdict.REVIEW
    assert decision.reasons == ("stale_claim:vendor_gstin",)


def test_a_scan_with_only_unanchored_values_goes_to_review() -> None:
    claims = [claim(n, anchor="unanchored") for n in sorted(REQUIRED_FIELDS)]
    decision = decide(claims, risk_tier="AUTO")
    assert decision.verdict is Verdict.REVIEW
    assert len(decision.reasons) == len(REQUIRED_FIELDS)


def test_a_review_tier_never_advances_even_with_perfect_claims() -> None:
    decision = decide(full(), risk_tier="REVIEW")
    assert (decision.verdict, decision.reasons) == (Verdict.REVIEW, ("risk_review",))


def test_block_tier_and_duplicates_block_and_win_over_review_reasons() -> None:
    assert decide([], risk_tier="BLOCK").verdict is Verdict.BLOCK
    both = decide([], risk_tier="REVIEW", duplicate=True)
    assert (both.verdict, both.reasons) == (Verdict.BLOCK, ("duplicate_invoice",))


@pytest.mark.parametrize("tier", ["", "auto", "OK", "PAY"])
def test_an_unknown_risk_tier_fails_closed(tier: str) -> None:
    decision = decide(full(), risk_tier=tier)
    assert decision.verdict is Verdict.REVIEW
    assert "unknown_risk_tier" in decision.reasons


def test_an_unknown_anchor_status_is_treated_as_unanchored() -> None:
    claims = [
        claim(n, anchor="trusted" if n == "grand_total" else "anchored")
        for n in sorted(REQUIRED_FIELDS)
    ]
    assert decide(claims, risk_tier="AUTO").reasons == ("unanchored:grand_total",)


def test_line_level_claims_do_not_satisfy_header_requirements() -> None:
    lines = [claim(n, line=1) for n in sorted(REQUIRED_FIELDS)]
    assert decide(lines, risk_tier="AUTO").verdict is Verdict.REVIEW


def test_reasons_are_sorted_and_deterministic() -> None:
    decision = decide([], risk_tier="REVIEW")
    assert list(decision.reasons) == sorted(decision.reasons)
