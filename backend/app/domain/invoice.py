"""Pure interpretation and validation of extracted invoice data (no I/O, no floats).

Invariant: issue details never contain raw identifiers (GSTIN, account number, IFSC);
only field names, line numbers, reason codes and paise differences.

Business assumptions (UNVERIFIED, recorded in D-012): totals must match within Rs 1 to
allow for round-off lines; line amounts within 1 paisa; the schema has no discount column.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.domain.errors import ValidationError
from app.domain.extraction import RawInvoice
from app.domain.indian_ids import validate_bank_account_number, validate_gstin, validate_ifsc
from app.domain.money import Money
from app.domain.parsing import (
    parse_amount,
    parse_date,
    parse_quantity,
    parse_rate_bp,
    parse_unit_price,
)

DEFAULT_TOLERANCE_PAISE = 100
LINE_TOLERANCE_PAISE = 1
FUTURE_DATE_GRACE = timedelta(days=1)
_INR_NAMES = frozenset({"₹", "INR", "RS", "RS.", "RUPEES", "INDIAN RUPEE", "INDIAN RUPEES"})

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Issue:
    """A validation finding with a stable machine code."""

    code: str
    severity: Severity
    field: str
    details: dict[str, object]


@dataclass(frozen=True)
class LineData:
    """One interpreted invoice line; None means the value was missing or unparseable."""

    line_no: int
    description: str
    hsn_sac: str | None
    qty: Decimal | None
    unit_price: Decimal | None
    taxable: Money | None
    tax_rate_bp: int | None


@dataclass(frozen=True)
class InvoiceData:
    """Typed invoice values interpreted from a transcription."""

    vendor_name: str | None
    vendor_gstin: str | None
    invoice_number: str | None
    invoice_date: date | None
    due_date: date | None
    po_number: str | None
    currency: str | None
    taxable_total: Money | None
    cgst: Money | None
    sgst: Money | None
    igst: Money | None
    grand_total: Money | None
    payee_account_number: str | None
    payee_ifsc: str | None
    lines: tuple[LineData, ...]


@dataclass(frozen=True)
class ValidationContext:
    """Facts from outside the document: today's date and the known state codes."""

    today: date
    buyer_state_code: str | None = None
    vendor_state_code: str | None = None
    tolerance_paise: int = DEFAULT_TOLERANCE_PAISE


def _parse_currency(value: str) -> str:
    text = " ".join(value.split()).upper()
    if text in _INR_NAMES:
        return "INR"
    if len(text) == 3 and text.isascii() and text.isalpha():
        return text
    raise ValidationError(
        "Cannot parse value.",
        details={"field": "currency", "reason": "unknown_currency"},
    )


def _compact_upper(value: str) -> str:
    return "".join(value.split()).upper()


def interpret(raw: RawInvoice) -> tuple[InvoiceData, list[Issue]]:
    """Turn a transcription into typed values; unparseable fields become issues and None."""
    issues: list[Issue] = []
    header = raw.header

    def attempt[T](
        field: str,
        value: str | None,
        parse: Callable[[str], T],
        line_no: int | None = None,
    ) -> T | None:
        if value is None:
            return None
        try:
            return parse(value)
        except ValidationError as exc:
            reason = exc.details.get("reason")
            details: dict[str, object] = {
                "reason": reason if isinstance(reason, str) else "unknown"
            }
            if line_no is not None:
                details["line_no"] = line_no
            issues.append(Issue("unparseable_field", "error", field, details))
            return None

    lines: list[LineData] = []
    for number, line in enumerate(raw.lines, start=1):
        lines.append(
            LineData(
                line_no=number,
                description=line.get("description") or "",
                hsn_sac=attempt("hsn_sac", line.get("hsn_sac"), _compact_upper, number),
                qty=attempt(
                    "qty",
                    line.get("qty"),
                    lambda v: parse_quantity(v, field="qty"),
                    number,
                ),
                unit_price=attempt(
                    "unit_price",
                    line.get("unit_price"),
                    lambda v: parse_unit_price(v, field="unit_price"),
                    number,
                ),
                taxable=attempt(
                    "taxable_amount",
                    line.get("taxable_amount"),
                    lambda v: parse_amount(v, field="taxable_amount"),
                    number,
                ),
                tax_rate_bp=attempt(
                    "tax_rate",
                    line.get("tax_rate"),
                    lambda v: parse_rate_bp(v, field="tax_rate"),
                    number,
                ),
            )
        )

    data = InvoiceData(
        vendor_name=header.get("vendor_name"),
        vendor_gstin=attempt("vendor_gstin", header.get("vendor_gstin"), _compact_upper),
        invoice_number=header.get("invoice_number"),
        invoice_date=attempt(
            "invoice_date",
            header.get("invoice_date"),
            lambda v: parse_date(v, field="invoice_date"),
        ),
        due_date=attempt(
            "due_date",
            header.get("due_date"),
            lambda v: parse_date(v, field="due_date"),
        ),
        po_number=header.get("po_number"),
        currency=attempt("currency", header.get("currency"), _parse_currency),
        taxable_total=attempt(
            "taxable_total",
            header.get("taxable_total"),
            lambda v: parse_amount(v, field="taxable_total"),
        ),
        cgst=attempt(
            "cgst_total",
            header.get("cgst_total"),
            lambda v: parse_amount(v, field="cgst_total"),
        ),
        sgst=attempt(
            "sgst_total",
            header.get("sgst_total"),
            lambda v: parse_amount(v, field="sgst_total"),
        ),
        igst=attempt(
            "igst_total",
            header.get("igst_total"),
            lambda v: parse_amount(v, field="igst_total"),
        ),
        grand_total=attempt(
            "grand_total",
            header.get("grand_total"),
            lambda v: parse_amount(v, field="grand_total"),
        ),
        payee_account_number=attempt(
            "payee_account_number",
            header.get("payee_account_number"),
            lambda v: "".join(v.split()),
        ),
        payee_ifsc=attempt("payee_ifsc", header.get("payee_ifsc"), _compact_upper),
        lines=tuple(lines),
    )
    return data, issues


def _reason(exc: ValidationError) -> str:
    reason = exc.details.get("reason")
    return reason if isinstance(reason, str) else "unknown"


def _paise(value: Money | None) -> int:
    return 0 if value is None else value.amount_paise


def _round_paise(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _check_required(data: InvoiceData, issues: list[Issue]) -> None:
    required: tuple[tuple[str, object], ...] = (
        ("invoice_number", data.invoice_number),
        ("invoice_date", data.invoice_date),
        ("grand_total", data.grand_total),
    )
    for name, value in required:
        if value is None:
            issues.append(Issue("missing_required_field", "error", name, {}))
    if data.vendor_name is None and data.vendor_gstin is None:
        issues.append(Issue("missing_required_field", "error", "vendor", {}))
    if not data.lines:
        issues.append(Issue("missing_required_field", "error", "lines", {}))
    if data.currency is not None and data.currency != "INR":
        issues.append(Issue("unsupported_currency", "warning", "currency", {}))


def _check_identifiers(
    data: InvoiceData,
    ctx: ValidationContext,
    issues: list[Issue],
) -> str | None:
    """Validate identifiers; return the GSTIN state code when the GSTIN is valid."""
    state_code: str | None = None
    if data.vendor_gstin is not None:
        try:
            gstin = validate_gstin(data.vendor_gstin)
        except ValidationError as exc:
            reason = _reason(exc)
            code = "gstin_bad_checksum" if reason == "bad_checksum" else "gstin_invalid"
            issues.append(Issue(code, "error", "vendor_gstin", {"reason": reason}))
        else:
            state_code = gstin[:2]
            if ctx.vendor_state_code is not None and state_code != ctx.vendor_state_code:
                issues.append(Issue("gstin_state_mismatch", "error", "vendor_gstin", {}))
    if data.payee_ifsc is not None:
        try:
            validate_ifsc(data.payee_ifsc)
        except ValidationError as exc:
            issues.append(Issue("ifsc_invalid", "error", "payee_ifsc", {"reason": _reason(exc)}))
    if data.payee_account_number is not None:
        try:
            validate_bank_account_number(data.payee_account_number)
        except ValidationError as exc:
            issues.append(
                Issue(
                    "bank_account_invalid",
                    "error",
                    "payee_account_number",
                    {"reason": _reason(exc)},
                )
            )
    if (data.payee_account_number is None) != (data.payee_ifsc is None):
        issues.append(Issue("incomplete_bank_details", "warning", "payee_account_number", {}))
    return state_code


def _check_dates(data: InvoiceData, ctx: ValidationContext, issues: list[Issue]) -> None:
    if data.invoice_date is not None and data.due_date is not None:
        if data.due_date < data.invoice_date:
            issues.append(Issue("due_before_invoice", "error", "due_date", {}))
    if data.invoice_date is not None and data.invoice_date > ctx.today + FUTURE_DATE_GRACE:
        issues.append(Issue("future_invoice_date", "warning", "invoice_date", {}))


def _check_signs(data: InvoiceData, issues: list[Issue]) -> None:
    amounts: tuple[tuple[str, Money | None], ...] = (
        ("taxable_total", data.taxable_total),
        ("cgst_total", data.cgst),
        ("sgst_total", data.sgst),
        ("igst_total", data.igst),
        ("grand_total", data.grand_total),
    )
    for name, value in amounts:
        if value is not None and value.amount_paise < 0:
            issues.append(Issue("negative_amount", "error", name, {}))
    for line in data.lines:
        details: dict[str, object] = {"line_no": line.line_no}
        if line.taxable is not None and line.taxable.amount_paise < 0:
            issues.append(Issue("negative_amount", "error", "taxable_amount", details))
        if line.qty is not None and line.qty < 0:
            issues.append(Issue("negative_amount", "error", "qty", details))


def _check_lines(data: InvoiceData, issues: list[Issue]) -> int | None:
    """Check qty x unit price against each taxable amount; return the taxable sum."""
    total = 0
    complete = bool(data.lines)
    for line in data.lines:
        if line.taxable is None:
            complete = False
        else:
            total += line.taxable.amount_paise
        if line.qty is not None and line.unit_price is not None and line.taxable is not None:
            expected = _round_paise(line.qty * line.unit_price * 100)
            difference = line.taxable.amount_paise - expected
            if abs(difference) > LINE_TOLERANCE_PAISE:
                issues.append(
                    Issue(
                        "line_arithmetic_mismatch",
                        "error",
                        "lines",
                        {"line_no": line.line_no, "difference_paise": difference},
                    )
                )
    return total if complete else None


def _expected_tax(data: InvoiceData) -> int | None:
    if not data.lines:
        return None
    total = 0
    for line in data.lines:
        if line.taxable is None or line.tax_rate_bp is None:
            return None
        total += line.taxable.apply_bps(line.tax_rate_bp).amount_paise
    return total


def _check_structure(
    data: InvoiceData,
    ctx: ValidationContext,
    supplier_state: str | None,
    issues: list[Issue],
) -> None:
    tolerance = ctx.tolerance_paise
    cgst, sgst, igst = _paise(data.cgst), _paise(data.sgst), _paise(data.igst)
    buyer_state = ctx.buyer_state_code
    reason: str | None = None
    if supplier_state is not None and buyer_state is not None:
        if supplier_state == buyer_state:
            if abs(igst) > tolerance:
                reason = "igst_on_intra_state"
            elif abs(cgst - sgst) > tolerance:
                reason = "cgst_sgst_unequal"
        elif abs(cgst) > tolerance or abs(sgst) > tolerance:
            reason = "cgst_sgst_on_inter_state"
    elif igst > tolerance and (cgst > tolerance or sgst > tolerance):
        reason = "mixed_tax_types"
    if reason is not None:
        issues.append(Issue("tax_structure_mismatch", "error", "tax", {"reason": reason}))


def _check_totals(
    data: InvoiceData,
    ctx: ValidationContext,
    lines_sum: int | None,
    supplier_state: str | None,
    issues: list[Issue],
) -> None:
    tolerance = ctx.tolerance_paise
    if data.taxable_total is not None and lines_sum is not None:
        difference = data.taxable_total.amount_paise - lines_sum
        if abs(difference) > tolerance:
            issues.append(
                Issue(
                    "taxable_total_mismatch",
                    "error",
                    "taxable_total",
                    {"difference_paise": difference},
                )
            )
    tax_sum = _paise(data.cgst) + _paise(data.sgst) + _paise(data.igst)
    expected_tax = _expected_tax(data)
    if expected_tax is not None and abs(tax_sum - expected_tax) > tolerance:
        issues.append(
            Issue(
                "tax_total_mismatch",
                "error",
                "tax",
                {"difference_paise": tax_sum - expected_tax},
            )
        )
    _check_structure(data, ctx, ctx.vendor_state_code or supplier_state, issues)
    basis = data.taxable_total.amount_paise if data.taxable_total is not None else lines_sum
    if data.grand_total is not None and basis is not None:
        difference = data.grand_total.amount_paise - (basis + tax_sum)
        if abs(difference) > tolerance:
            issues.append(
                Issue(
                    "grand_total_mismatch",
                    "error",
                    "grand_total",
                    {"difference_paise": difference},
                )
            )


def validate_invoice(data: InvoiceData, ctx: ValidationContext) -> list[Issue]:
    """Run every check and return all findings (empty means the invoice is consistent)."""
    issues: list[Issue] = []
    _check_required(data, issues)
    supplier_state = _check_identifiers(data, ctx, issues)
    _check_dates(data, ctx, issues)
    _check_signs(data, issues)
    lines_sum = _check_lines(data, issues)
    _check_totals(data, ctx, lines_sum, supplier_state, issues)
    return issues
