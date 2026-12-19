"""Deterministic rule-based extractor: the offline B1 baseline. Never touches the network.

It reads labelled lines such as 'Invoice No: X' and 'Grand Total 11,800.00'. It is a
development tool and an evaluation baseline, not a production extractor.
"""

import re
from typing import Any

from app.ai.gateway import StructuredRequest, StructuredResponse
from app.domain.ai import Usage
from app.domain.extraction import HEADER_FIELDS

MODEL_ID = "rule-based-b1"
_FLAGS = re.IGNORECASE
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("invoice_number", re.compile(r"^invoice\s*(?:no|number|#)\.?\s*[:\-]?\s*(\S+)", _FLAGS)),
    ("invoice_date", re.compile(r"^(?:invoice\s+)?date\s*[:\-]?\s*(.+)$", _FLAGS)),
    ("due_date", re.compile(r"^due\s*date\s*[:\-]?\s*(.+)$", _FLAGS)),
    ("vendor_gstin", re.compile(r"^gstin(?:\s*no)?\.?\s*[:\-]?\s*([0-9A-Za-z]{15})\b", _FLAGS)),
    (
        "po_number",
        re.compile(
            r"^(?:purchase\s*order|p\.?o\.?)(?:\s*(?:no|number)\.?)?\s*[:\-]\s*(\S+)",
            _FLAGS,
        ),
    ),
    ("taxable_total", re.compile(r"^taxable\s*(?:value|amount)\s*[:\-]?\s*(\S+)$", _FLAGS)),
    ("cgst_total", re.compile(r"^cgst\b.*?(\S+)$", _FLAGS)),
    ("sgst_total", re.compile(r"^sgst\b.*?(\S+)$", _FLAGS)),
    ("igst_total", re.compile(r"^igst\b.*?(\S+)$", _FLAGS)),
    ("grand_total", re.compile(r"^grand\s*total\s*[:\-]?\s*(\S+)$", _FLAGS)),
    (
        "payee_account_number",
        re.compile(
            r"^(?:a/c|account)(?:\s*(?:no|number))?\.?\s*[:\-]?\s*(\d[\d ]{7,22}\d)\b", _FLAGS
        ),
    ),
    ("payee_ifsc", re.compile(r"^ifsc(?:\s*code)?\s*[:\-]?\s*([A-Za-z0-9]{11})\b", _FLAGS)),
)
_LINE_RE = re.compile(
    r"^(?P<desc>.+?)\s+(?P<hsn>\d{4,8})\s+(?P<qty>[\d,.]+(?:\s+[A-Za-z]+)?)\s+"
    r"(?P<price>[\d,]+\.\d{2})\s+(?P<amount>[\d,]+\.\d{2})\s+(?P<rate>\d+(?:\.\d+)?%)$"
)
_SKIP_NAMES = frozenset({"tax invoice", "invoice"})


def extract_with_rules(text: str) -> dict[str, Any]:
    """Return the extraction schema's JSON for the page text produced by the pipeline."""
    result: dict[str, Any] = {name: None for name in HEADER_FIELDS}
    lines: list[dict[str, str | None]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("=== PAGE"):
            continue
        matched = False
        for name, pattern in _RULES:
            found = pattern.match(line)
            if found is not None:
                matched = True
                if result[name] is None:
                    result[name] = found.group(1).strip()
                break
        if matched:
            continue
        row = _LINE_RE.match(line)
        if row is not None:
            lines.append(
                {
                    "description": row.group("desc"),
                    "hsn_sac": row.group("hsn"),
                    "qty": row.group("qty"),
                    "unit_price": row.group("price"),
                    "taxable_amount": row.group("amount"),
                    "tax_rate": row.group("rate"),
                }
            )
        elif result["vendor_name"] is None and line.lower() not in _SKIP_NAMES:
            result["vendor_name"] = line
    result["lines"] = lines
    return result


class RuleBasedGateway:
    """A ModelGateway that answers with the rule-based extractor (zero cost)."""

    async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
        return StructuredResponse(
            data=extract_with_rules(request.text),
            usage=Usage(input_tokens=0, output_tokens=0),
            model_id=MODEL_ID,
            latency_ms=0,
            finish_reason="stop",
        )
