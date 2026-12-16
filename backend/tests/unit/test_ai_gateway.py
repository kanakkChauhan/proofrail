"""Unit tests for the fake gateway and the budget guard."""

import pytest

from app.ai.budget import BudgetedGateway
from app.ai.fake_gateway import FakeGateway
from app.ai.gateway import GatewayError, ImagePart, StructuredRequest
from app.domain.ai import ModelPrice, Usage
from app.domain.errors import BudgetExceededError

PRICE = ModelPrice(input_micro_usd_per_mtok=1_000_000, output_micro_usd_per_mtok=1_000_000)


def _request(text: str = "hello", images: int = 0, max_output: int = 100) -> StructuredRequest:
    return StructuredRequest(
        purpose="test",
        model_id="fake-model",
        system="sys",
        text=text,
        images=tuple(ImagePart("image/png", b"x") for _ in range(images)),
        json_schema={"type": "object"},
        max_output_tokens=max_output,
    )


async def test_scripted_responses_are_returned_in_order_and_recorded() -> None:
    gateway = FakeGateway([{"n": 1}, {"n": 2}])
    first = await gateway.generate_structured(_request("a"))
    second = await gateway.generate_structured(_request("b"))
    assert (first.data, second.data) == ({"n": 1}, {"n": 2})
    assert [r.text for r in gateway.requests] == ["a", "b"]
    assert first.model_id == "fake-model"
    assert first.finish_reason == "stop"


async def test_scripted_exception_is_raised_and_exhaustion_is_an_error() -> None:
    gateway = FakeGateway([GatewayError("boom", retryable=True)])
    with pytest.raises(GatewayError) as excinfo:
        await gateway.generate_structured(_request())
    assert (excinfo.value.reason, excinfo.value.retryable) == ("boom", True)
    with pytest.raises(GatewayError) as exhausted:
        await gateway.generate_structured(_request())
    assert exhausted.value.reason == "fake_gateway_exhausted"


async def test_handler_computes_the_response_from_the_request() -> None:
    gateway = FakeGateway(handler=lambda req: {"echo": req.text}, usage=Usage(7, 3))
    response = await gateway.generate_structured(_request("ping"))
    assert response.data == {"echo": "ping"}
    assert response.usage == Usage(7, 3)


async def test_responses_are_copies_so_callers_cannot_corrupt_the_script() -> None:
    scripted = {"items": [1]}
    gateway = FakeGateway(handler=lambda req: scripted)
    response = await gateway.generate_structured(_request())
    response.data["items"].append(2)
    assert scripted == {"items": [1]}


def test_image_bytes_are_not_in_the_repr() -> None:
    assert "x" * 5 not in repr(ImagePart("image/png", b"secret-bytes"))
    assert "secret-bytes" not in repr(ImagePart("image/png", b"secret-bytes"))


async def test_budget_guard_passes_when_under_the_cap() -> None:
    inner = FakeGateway([{"ok": True}])

    async def spent() -> int:
        return 0

    guarded = BudgetedGateway(inner, price=PRICE, cap_micro_usd=10_000, spent_micro_usd=spent)
    response = await guarded.generate_structured(_request("hi", max_output=100))
    assert response.data == {"ok": True}
    assert len(inner.requests) == 1


async def test_budget_guard_blocks_before_calling_the_model() -> None:
    inner = FakeGateway([{"ok": True}])

    async def spent() -> int:
        return 9_990

    guarded = BudgetedGateway(inner, price=PRICE, cap_micro_usd=10_000, spent_micro_usd=spent)
    with pytest.raises(BudgetExceededError):
        await guarded.generate_structured(_request("hi", max_output=100))
    assert inner.requests == []


async def test_budget_guard_counts_images_in_the_estimate() -> None:
    inner = FakeGateway([{"ok": True}])

    async def spent() -> int:
        return 0

    guarded = BudgetedGateway(inner, price=PRICE, cap_micro_usd=1_000, spent_micro_usd=spent)
    with pytest.raises(BudgetExceededError):
        await guarded.generate_structured(_request("hi", images=1, max_output=1))
    assert inner.requests == []
