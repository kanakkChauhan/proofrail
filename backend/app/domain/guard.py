"""The deterministic guard: decides from valid claims and risk, never from model say-so.

ADVANCE means "continue to matching". It is not permission to pay. Anything the guard
does not recognise fails closed to REVIEW.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

# Identifiers must be read at exactly one place on the page.
STRICT_FIELDS = frozenset(
    {"vendor_gstin", "invoice_number", "invoice_date", "payee_account_number", "payee_ifsc"}
)
# An invoice cannot advance without a valid claim for each of these.
REQUIRED_FIELDS = frozenset({"vendor_gstin", "invoice_number", "invoice_date", "grand_total"})
_KNOWN_TIERS = frozenset({"AUTO", "REVIEW", "BLOCK"})
_KNOWN_ANCHORS = frozenset({"anchored", "ambiguous", "unanchored"})


class Verdict(StrEnum):
    ADVANCE = "ADVANCE"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"


@dataclass(frozen=True)
class ClaimView:
    """The part of a claim the guard looks at."""

    field: str
    line_no: int | None
    status: str
    anchor_status: str


@dataclass(frozen=True)
class GuardDecision:
    """A verdict and every reason behind it, in a stable order."""

    verdict: Verdict
    reasons: tuple[str, ...]


def decide(
    claims: Iterable[ClaimView], *, risk_tier: str, duplicate: bool = False
) -> GuardDecision:
    """Decide what may happen to an invoice next."""
    block: list[str] = []
    if duplicate:
        block.append("duplicate_invoice")
    if risk_tier == "BLOCK":
        block.append("risk_block")
    if block:
        return GuardDecision(Verdict.BLOCK, tuple(sorted(block)))

    review: set[str] = set()
    if risk_tier not in _KNOWN_TIERS:
        review.add("unknown_risk_tier")
    elif risk_tier == "REVIEW":
        review.add("risk_review")

    claims = list(claims)
    header = [c for c in claims if c.line_no is None]
    valid = [c for c in header if c.status == "valid"]
    valid_fields = {c.field for c in valid}
    stale_fields = {c.field for c in header if c.status != "valid"}
    for name in sorted(REQUIRED_FIELDS - valid_fields):
        review.add(f"stale_claim:{name}" if name in stale_fields else f"missing_claim:{name}")
    for claim in (c for c in claims if c.status == "valid"):
        anchor = claim.anchor_status if claim.anchor_status in _KNOWN_ANCHORS else "unanchored"
        if anchor == "unanchored" or (claim.field in STRICT_FIELDS and anchor != "anchored"):
            review.add(f"unanchored:{claim.field}")

    if review:
        return GuardDecision(Verdict.REVIEW, tuple(sorted(review)))
    return GuardDecision(Verdict.ADVANCE, ())
