"""Invoice extraction schema and validation of untrusted model output (pure, no I/O).

The model only transcribes: every value is the text exactly as printed, or null. Turning
that text into numbers and dates is done by deterministic code (app.domain.parsing).
"""

import unicodedata
from dataclasses import dataclass
from typing import Any

from app.domain.errors import ValidationError

HEADER_FIELDS: tuple[str, ...] = (
    "vendor_name",
    "vendor_gstin",
    "invoice_number",
    "invoice_date",
    "due_date",
    "po_number",
    "currency",
    "taxable_total",
    "cgst_total",
    "sgst_total",
    "igst_total",
    "grand_total",
    "payee_account_number",
    "payee_ifsc",
)
LINE_FIELDS: tuple[str, ...] = (
    "description",
    "hsn_sac",
    "qty",
    "unit_price",
    "taxable_amount",
    "tax_rate",
)
MAX_LINES = 200
MAX_FIELD_CHARS = 300

_LINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {name: {"type": ["string", "null"]} for name in LINE_FIELDS},
    "required": list(LINE_FIELDS),
    "additionalProperties": False,
}

# Neutral JSON Schema; the Gemini adapter (M3-F) translates it to the provider's dialect.
INVOICE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{name: {"type": ["string", "null"]} for name in HEADER_FIELDS},
        "lines": {"type": "array", "items": _LINE_SCHEMA, "maxItems": MAX_LINES},
    },
    "required": [*HEADER_FIELDS, "lines"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class RawInvoice:
    """Cleaned transcription: header fields and line items as printed (or None)."""

    header: dict[str, str | None]
    lines: tuple[dict[str, str | None], ...]


def _bad(field: str) -> ValidationError:
    return ValidationError(
        "Model output has the wrong shape.",
        details={"reason": "bad_model_output", "field": field},
    )


def _clean_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _bad(field)
    text = " ".join(value.split())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cc")
    return text[:MAX_FIELD_CHARS] or None


def parse_model_output(data: object) -> RawInvoice:
    """Validate untrusted model output. Unknown keys are ignored; wrong types are rejected."""
    if not isinstance(data, dict):
        raise _bad("root")
    header = {name: _clean_text(data.get(name), name) for name in HEADER_FIELDS}
    raw_lines = data.get("lines")
    if raw_lines is None:
        raw_lines = []
    if not isinstance(raw_lines, list) or len(raw_lines) > MAX_LINES:
        raise _bad("lines")
    lines: list[dict[str, str | None]] = []
    for item in raw_lines:
        if not isinstance(item, dict):
            raise _bad("lines")
        lines.append({name: _clean_text(item.get(name), name) for name in LINE_FIELDS})
    return RawInvoice(header=header, lines=tuple(lines))
