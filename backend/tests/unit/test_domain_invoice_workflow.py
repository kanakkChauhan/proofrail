"""The guard moves invoices only from guardable statuses, and fails closed elsewhere."""

import pytest

from app.domain.guard import REQUIRED_FIELDS, ClaimView, GuardDecision, Verdict, decide
from app.domain.invoice_workflow import next_status

ADVANCE = GuardDecision(Verdict.ADVANCE, ())


@pytest.mark.parametrize(
    ("verdict", "reasons", "expected"),
    [
        (Verdict.ADVANCE, (), "VALIDATING"),
        (Verdict.REVIEW, ("risk_review",), "EXTRACTION_REVIEW"),
        (Verdict.BLOCK, ("duplicate_invoice",), "DUPLICATE_BLOCKED"),
        (Verdict.BLOCK, ("risk_block",), "ON_HOLD"),
    ],
)
def test_each_verdict_has_one_target(
    verdict: Verdict, reasons: tuple[str, ...], expected: str
) -> None:
    decision = GuardDecision(verdict, reasons)
    assert next_status("VALIDATING", decision) == expected
    assert next_status("EXTRACTION_REVIEW", decision) == expected


@pytest.mark.parametrize(
    "status", ["ON_HOLD", "DUPLICATE_BLOCKED", "REJECTED", "APPROVED", "PAID_VERIFIED", "junk"]
)
def test_the_guard_cannot_move_other_statuses(status: str) -> None:
    assert next_status(status, ADVANCE) is None


def test_an_unanchored_line_value_blocks_advancement() -> None:
    claims = [ClaimView(n, None, "valid", "anchored") for n in REQUIRED_FIELDS]
    claims.append(ClaimView("unit_price", 1, "valid", "unanchored"))
    decision = decide(iter(claims), risk_tier="AUTO")
    assert decision.reasons == ("unanchored:unit_price",)
