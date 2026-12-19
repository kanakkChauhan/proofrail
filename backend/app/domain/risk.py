"""Pure risk-tier rules for extraction results (decisions recorded in D-012).

AUTO   : no human review of the extraction is needed (NOT permission to pay).
REVIEW : a person must look at the extraction before it is used.
BLOCK  : cannot proceed as extracted (duplicate, unusable bank details, inactive vendor).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from app.domain.anchoring import AnchorStatus
from app.domain.invoice import Issue

Tier = Literal["AUTO", "REVIEW", "BLOCK"]

CRITICAL_FIELDS = frozenset(
    {
        "vendor_gstin",
        "invoice_number",
        "invoice_date",
        "taxable_total",
        "cgst_total",
        "sgst_total",
        "igst_total",
        "grand_total",
        "payee_account_number",
        "payee_ifsc",
    }
)
# Several matches are suspicious for identifiers; for amounts the arithmetic corroborates.
STRICT_ANCHOR_FIELDS = frozenset(
    {"vendor_gstin", "invoice_number", "payee_account_number", "payee_ifsc"}
)
BLOCKING_CODES = frozenset({"ifsc_invalid", "bank_account_invalid", "vendor_not_active"})


@dataclass(frozen=True)
class RiskAssessment:
    """The tier and the de-duplicated, ordered reasons behind it."""

    tier: Tier
    reasons: tuple[str, ...]


def assess_risk(
    *,
    anchor_status: Mapping[str, AnchorStatus],
    issues: Sequence[Issue],
    duplicate: bool,
) -> RiskAssessment:
    """Combine anchoring, validation issues and duplicate detection into one tier."""
    block: list[str] = []
    review: list[str] = []
    if duplicate:
        block.append("duplicate_invoice")
    for issue in issues:
        (block if issue.code in BLOCKING_CODES else review).append(issue.code)
    for name in sorted(anchor_status):
        if name not in CRITICAL_FIELDS:
            continue
        status = anchor_status[name]
        if status == "unanchored":
            review.append(f"unanchored:{name}")
        elif status == "ambiguous" and name in STRICT_ANCHOR_FIELDS:
            review.append(f"ambiguous:{name}")
    reasons = tuple(dict.fromkeys([*block, *review]))
    if block:
        return RiskAssessment("BLOCK", reasons)
    if review:
        return RiskAssessment("REVIEW", reasons)
    return RiskAssessment("AUTO", ())
