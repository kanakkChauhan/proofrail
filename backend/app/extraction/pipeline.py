"""Invoice extraction step: model transcription, anchoring and interpretation.

No database access. Never call this while a database transaction is open.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.ai.gateway import ModelGateway, StructuredRequest
from app.domain.ai import ModelPrice, Usage, cost_micro_usd
from app.domain.anchoring import Anchor, AnchorStatus, PageWords, anchor_text, build_index
from app.domain.errors import ValidationError
from app.domain.extraction import (
    HEADER_FIELDS,
    INVOICE_JSON_SCHEMA,
    LINE_FIELDS,
    RawInvoice,
    parse_model_output,
)
from app.domain.invoice import InvoiceData, Issue, interpret
from app.extraction.prompts import PROMPT_VERSION, SYSTEM_PROMPT, build_user_text

STRATEGY_TEXT_LAYER = "text_layer"
PURPOSE = "invoice.extract"


@dataclass(frozen=True)
class FieldResult:
    """One transcribed value and where (if anywhere) it was found on the page."""

    field: str
    line_no: int | None
    raw: str
    anchor: Anchor


@dataclass(frozen=True)
class ExtractionOutcome:
    """Everything produced by one extraction call, ready to be validated and stored."""

    strategy: str
    prompt_version: str
    model_id: str
    usage: Usage
    cost_micro_usd: int
    raw: RawInvoice
    fields: tuple[FieldResult, ...]
    data: InvoiceData
    parse_issues: tuple[Issue, ...]

    def unanchored(self) -> tuple[FieldResult, ...]:
        """Fields the model reported that could not be found in the document."""
        return tuple(f for f in self.fields if f.anchor.status == "unanchored")

    def header_anchor_status(self) -> dict[str, AnchorStatus]:
        """Anchor status of every header field the model reported."""
        return {f.field: f.anchor.status for f in self.fields if f.line_no is None}


async def extract_invoice(
    gateway: ModelGateway,
    *,
    model_id: str,
    price: ModelPrice,
    pages: Sequence[PageWords],
    max_output_tokens: int,
) -> ExtractionOutcome:
    """Run text-layer extraction. Raises ValidationError when there is no text layer."""
    if not any(page.words for page in pages):
        raise ValidationError("Document has no text layer.", details={"reason": "no_text_layer"})
    request = StructuredRequest(
        purpose=PURPOSE,
        model_id=model_id,
        system=SYSTEM_PROMPT,
        text=build_user_text(pages),
        images=(),
        json_schema=INVOICE_JSON_SCHEMA,
        max_output_tokens=max_output_tokens,
    )
    response = await gateway.generate_structured(request)
    raw = parse_model_output(response.data)

    index = build_index(pages)
    fields: list[FieldResult] = []
    for name in HEADER_FIELDS:
        value = raw.header.get(name)
        if value is not None:
            fields.append(FieldResult(name, None, value, anchor_text(value, index)))
    for number, line in enumerate(raw.lines, start=1):
        for name in LINE_FIELDS:
            value = line.get(name)
            if value is not None:
                fields.append(FieldResult(name, number, value, anchor_text(value, index)))

    data, parse_issues = interpret(raw)
    return ExtractionOutcome(
        strategy=STRATEGY_TEXT_LAYER,
        prompt_version=PROMPT_VERSION,
        model_id=response.model_id,
        usage=response.usage,
        cost_micro_usd=cost_micro_usd(response.usage, price),
        raw=raw,
        fields=tuple(fields),
        data=data,
        parse_issues=tuple(parse_issues),
    )
