"""Deterministic parsers for text printed on Indian invoices (no I/O, no floats).

Invariant: parse errors carry only a field name and a reason code, never the raw text.
"""

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.domain.errors import ValidationError
from app.domain.money import Money

MAX_NUMBER_TEXT = 40
MAX_INVOICE_NUMBER_LENGTH = 64
MIN_YEAR = 2000
MAX_YEAR = 2100
CURRENCY_PREFIXES = ("₹", "rs.", "rs", "inr")
DATE_FORMATS = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%Y-%m-%d",
    "%d %b %Y",
    "%d %B %Y",
    "%d-%b-%Y",
    "%d/%b/%Y",
    "%b %d, %Y",
    "%B %d, %Y",
)
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?", re.ASCII)
_QTY_RE = re.compile(r"(-?[\d,]*\d(?:\.\d+)?)\s*([a-z./]{0,10})", re.ASCII)
_RATE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%?", re.ASCII)


def _bad(field: str, reason: str) -> ValidationError:
    return ValidationError("Cannot parse value.", details={"field": field, "reason": reason})


def _clean(raw: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", raw).strip().lower().split())


def _to_decimal(text: str, field: str, max_places: int) -> Decimal:
    try:
        value = Decimal(text)
        if value != value.quantize(Decimal(1).scaleb(-max_places)):
            raise _bad(field, "too_many_decimals")
    except InvalidOperation:
        raise _bad(field, "invalid_number") from None
    return value


def _number_text(raw: str, field: str) -> str:
    text = _clean(raw)
    if not text or len(text) > MAX_NUMBER_TEXT:
        raise _bad(field, "empty_or_too_long")
    for prefix in CURRENCY_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
            break
    if text.endswith("/-"):
        text = text[:-2].strip()
    text = text.replace(" ", "")
    if "," in text and "." in text and text.rfind(",") > text.rfind("."):
        raise _bad(field, "ambiguous_separators")
    text = text.replace(",", "")
    if not _NUMBER_RE.fullmatch(text):
        raise _bad(field, "invalid_number")
    return text


def parse_amount(raw: str, *, field: str) -> Money:
    """Parse a rupee amount with at most two decimals into Money (paise)."""
    return Money.from_rupees(_to_decimal(_number_text(raw, field), field, 2))


def parse_unit_price(raw: str, *, field: str) -> Decimal:
    """Parse a unit price in rupees with at most four decimals (kept exact)."""
    return _to_decimal(_number_text(raw, field), field, 4)


def parse_quantity(raw: str, *, field: str) -> Decimal:
    """Parse a quantity (up to three decimals); a trailing unit such as 'Nos' is ignored."""
    match = _QTY_RE.fullmatch(_clean(raw))
    if match is None:
        raise _bad(field, "invalid_quantity")
    return _to_decimal(match.group(1).replace(",", ""), field, 3)


def parse_rate_bp(raw: str, *, field: str) -> int:
    """Parse a tax rate printed as a percentage ('18%', '18', '2.5 %') into basis points."""
    match = _RATE_RE.fullmatch(_clean(raw))
    if match is None:
        raise _bad(field, "invalid_rate")
    basis_points = Decimal(match.group(1)) * 100
    if basis_points != basis_points.to_integral_value():
        raise _bad(field, "too_precise")
    if basis_points > 10_000:
        raise _bad(field, "out_of_range")
    return int(basis_points)


def parse_date(raw: str, *, field: str) -> date:
    """Parse an invoice date. Day-first; two-digit years are rejected as ambiguous."""
    text = " ".join(unicodedata.normalize("NFKC", raw).split())
    if not text or len(text) > 30:
        raise _bad(field, "invalid_date")
    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        if not MIN_YEAR <= parsed.year <= MAX_YEAR:
            raise _bad(field, "year_out_of_range")
        return parsed
    raise _bad(field, "invalid_date")


def normalize_invoice_number(raw: str) -> str:
    """Upper-case and keep only ASCII letters and digits (INV-001 equals inv/001)."""
    text = unicodedata.normalize("NFKC", raw).upper()
    normalized = "".join(ch for ch in text if ch.isascii() and ch.isalnum())
    if not normalized or len(normalized) > MAX_INVOICE_NUMBER_LENGTH:
        raise _bad("invoice_number", "bad_invoice_number")
    return normalized


def fiscal_year_for(value: date) -> str:
    """Indian financial year (April to March) as 'YYYY-YY', for example 2026-27."""
    start = value.year if value.month >= 4 else value.year - 1
    return f"{start}-{(start + 1) % 100:02d}"
