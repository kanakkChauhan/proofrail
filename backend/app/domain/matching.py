"""Deterministic three-way matching foundations: invoice lines, PO lines, goods receipts."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.domain.invoice import Issue, LineData

DEFAULT_PRICE_TOLERANCE_PAISE = 1


@dataclass(frozen=True)
class PoLineRef:
    """The parts of a purchase-order line that matching needs."""

    line_no: int
    item_code: str | None
    description: str
    qty: Decimal
    unit_price_paise: int
    tax_rate_bp: int


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def propose_mapping(
    invoice_lines: Sequence[LineData],
    po_lines: Sequence[PoLineRef],
) -> dict[int, int]:
    """Map invoice line numbers to PO line numbers by exact description or item code.

    Matching is case- and whitespace-insensitive and each PO line is used at most once;
    anything else stays unmapped for a person to decide.
    """
    used: set[int] = set()
    mapping: dict[int, int] = {}
    for line in invoice_lines:
        wanted = _key(line.description)
        if not wanted:
            continue
        for po in po_lines:
            if po.line_no in used:
                continue
            keys = {_key(po.description)}
            if po.item_code:
                keys.add(_key(po.item_code))
            if wanted in keys:
                mapping[line.line_no] = po.line_no
                used.add(po.line_no)
                break
    return mapping


def three_way_issues(
    invoice_lines: Sequence[LineData],
    po_lines: Sequence[PoLineRef],
    received: Mapping[int, Decimal],
    mapping: Mapping[int, int],
    *,
    price_tolerance_paise: int = DEFAULT_PRICE_TOLERANCE_PAISE,
) -> list[Issue]:
    """Compare mapped lines on price, tax rate, billed quantity and received quantity."""
    po_by_no = {p.line_no: p for p in po_lines}
    issues: list[Issue] = []
    for line in invoice_lines:
        po_no = mapping.get(line.line_no)
        po = po_by_no.get(po_no) if po_no is not None else None
        details: dict[str, object] = {"line_no": line.line_no}
        if po is None:
            issues.append(Issue("unmapped_line", "warning", "lines", details))
            continue
        if line.unit_price is not None:
            billed = int((line.unit_price * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            difference = billed - po.unit_price_paise
            if abs(difference) > price_tolerance_paise:
                issues.append(
                    Issue(
                        "price_mismatch",
                        "error",
                        "lines",
                        {"line_no": line.line_no, "difference_paise": difference},
                    )
                )
        if line.tax_rate_bp is not None and line.tax_rate_bp != po.tax_rate_bp:
            issues.append(Issue("tax_rate_mismatch", "error", "lines", details))
        if line.qty is not None:
            if line.qty > po.qty:
                issues.append(Issue("qty_exceeds_po", "error", "lines", details))
            if line.qty > received.get(po.line_no, Decimal(0)):
                issues.append(Issue("qty_exceeds_received", "error", "lines", details))
    return issues


@dataclass(frozen=True)
class MatchDecision:
    """Deterministic workflow decision after three-way matching."""

    status: str
    issue_codes: tuple[str, ...]


def decide_match_status(
    issues: Sequence[Issue],
    *,
    has_po: bool,
    has_lines: bool,
    risk_tier: str,
) -> MatchDecision:
    """Choose the next invoice status after gated three-way matching.

    Fail-closed:
    - Missing PO, empty invoice lines, or any matching issue -> EXCEPTION
    - Zero issues and risk_tier == 'AUTO' -> READY_FOR_PAYMENT
    - Zero issues and any non-AUTO risk tier -> EXTRACTION_REVIEW
    """
    codes: list[str] = []
    if not has_po:
        codes.append("po_missing")
    if not has_lines:
        codes.append("no_invoice_lines")
    codes.extend(issue.code for issue in issues)
    if codes:
        return MatchDecision("EXCEPTION", tuple(codes))
    if risk_tier == "AUTO":
        return MatchDecision("READY_FOR_PAYMENT", ())
    return MatchDecision("EXTRACTION_REVIEW", ("risk_not_auto",))
