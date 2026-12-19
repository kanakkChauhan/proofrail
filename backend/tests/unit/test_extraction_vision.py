"""Vision extraction: values are transcribed but can never be anchored."""

from typing import Any, cast

import pytest

from app.ai.fake_gateway import FakeGateway
from app.domain.ai import ModelPrice
from app.domain.errors import ValidationError
from app.domain.extraction import HEADER_FIELDS
from app.domain.invoice import ValidationContext, validate_invoice
from app.domain.risk import assess_risk
from app.extraction.vision import MAX_VISION_IMAGES, VISION_SYSTEM_PROMPT, extract_invoice_vision

PRICE = ModelPrice(input_micro_usd_per_mtok=300_000, output_micro_usd_per_mtok=2_500_000)


def answer() -> dict[str, Any]:
    data: dict[str, Any] = {name: None for name in HEADER_FIELDS}
    data.update(invoice_number="INV-9", grand_total="1,180.00", vendor_gstin="27AAPFU0939F1ZV")
    data["lines"] = []
    return data


async def test_every_reported_value_is_unanchored_and_forces_review() -> None:
    gateway = FakeGateway([answer()])
    images = cast("Any", [object()])
    outcome = await extract_invoice_vision(
        gateway, model_id="m", price=PRICE, images=images, max_output_tokens=100
    )
    assert outcome.strategy == "vision"
    assert len(outcome.unanchored()) == len(outcome.fields) == 3
    status = outcome.header_anchor_status()
    assert set(status.values()) == {"unanchored"}
    risk = assess_risk(
        anchor_status=status,
        issues=validate_invoice(
            outcome.data, ValidationContext(today=__import__("datetime").date(2026, 12, 16))
        ),
        duplicate=False,
    )
    assert risk.tier == "REVIEW"
    assert "unanchored:invoice_number" in risk.reasons
    request = gateway.requests[0]
    assert request.system == VISION_SYSTEM_PROMPT
    assert len(request.images) == 1


async def test_no_images_and_too_many_images_never_call_the_model() -> None:
    gateway = FakeGateway([answer()])
    for images, reason in (
        ([], "no_images"),
        ([object()] * (MAX_VISION_IMAGES + 1), "too_many_pages_for_vision"),
    ):
        with pytest.raises(ValidationError) as excinfo:
            await extract_invoice_vision(
                gateway,
                model_id="m",
                price=PRICE,
                images=cast("Any", images),
                max_output_tokens=100,
            )
        assert excinfo.value.details["reason"] == reason
    assert gateway.requests == []
