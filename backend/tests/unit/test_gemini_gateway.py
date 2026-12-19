"""Gemini gateway tests over a fake HTTP transport: no network, no key."""

import json
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from app.ai.gateway import GatewayError, StructuredRequest
from app.ai.gemini_gateway import GeminiGateway

KEY = "test-key-123"


def request(model_id: str = "gemini-test", images: object = ()) -> StructuredRequest:
    return StructuredRequest(
        purpose="invoice.extract",
        model_id=model_id,
        system="sys",
        text="doc text",
        images=cast("Any", images),
        json_schema={"type": "object"},
        max_output_tokens=100,
    )


def ok_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps({"a": 1})}]}, "finishReason": "STOP"}
        ],
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 5,
            "thoughtsTokenCount": 3,
        },
    }
    payload.update(overrides)
    return payload


def gateway(handler: Any) -> GeminiGateway:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GeminiGateway(client, api_key=KEY, base_url="https://example.test/v1beta/")


async def test_success_parses_data_usage_and_sends_the_documented_request() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=ok_payload())

    gw = gateway(handler)
    response = await gw.generate_structured(request())
    await gw.aclose()

    assert response.data == {"a": 1}
    assert (response.usage.input_tokens, response.usage.output_tokens) == (10, 8)
    assert (response.model_id, response.finish_reason) == ("gemini-test", "stop")
    sent = seen[0]
    assert sent.url.path.endswith("/models/gemini-test:generateContent")
    assert sent.headers["x-goog-api-key"] == KEY
    assert KEY not in str(sent.url)
    body = json.loads(sent.content)
    config = body["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["maxOutputTokens"] == 100
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    assert body["contents"][0]["parts"] == [{"text": "doc text"}]


async def test_images_are_sent_as_base64_inline_data() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json=ok_payload())

    image = SimpleNamespace(mime_type="image/png", data=b"\x89PNG")
    gw = gateway(handler)
    await gw.generate_structured(request(images=(image,)))
    await gw.aclose()
    part = bodies[0]["contents"][0]["parts"][1]["inlineData"]
    assert part == {"mimeType": "image/png", "data": "iVBORw=="}


@pytest.mark.parametrize(
    ("status", "reason", "retryable"),
    [
        (429, "rate_limited", True),
        (500, "upstream_unavailable", True),
        (503, "upstream_unavailable", True),
        (408, "upstream_unavailable", True),
        (400, "bad_request", False),
        (404, "bad_request", False),
        (401, "auth_failed", False),
        (403, "auth_failed", False),
    ],
)
async def test_http_errors_map_to_reasons_without_leaking_anything(
    status: int, reason: str, retryable: bool
) -> None:
    gw = gateway(lambda req: httpx.Response(status, text=f"echo doc text {KEY}"))
    with pytest.raises(GatewayError) as excinfo:
        await gw.generate_structured(request())
    await gw.aclose()
    assert excinfo.value.reason == reason
    assert excinfo.value.retryable is retryable
    assert KEY not in str(excinfo.value) + repr(excinfo.value)
    assert "doc text" not in str(excinfo.value)


@pytest.mark.parametrize(
    ("payload", "reason", "retryable"),
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "blocked", False),
        ({"candidates": []}, "empty_response", True),
        (ok_payload(candidates=[{"finishReason": "MAX_TOKENS"}]), "truncated", False),
        (ok_payload(candidates=[{"finishReason": "SAFETY"}]), "unfinished", False),
        (
            ok_payload(candidates=[{"content": {"parts": [{"text": "not json"}]}}]),
            "bad_response",
            True,
        ),
        (ok_payload(candidates=[{"content": {}}]), "bad_response", True),
        ([1, 2], "bad_response", True),
    ],
)
async def test_unusable_200_responses_are_classified(
    payload: Any, reason: str, retryable: bool
) -> None:
    gw = gateway(lambda req: httpx.Response(200, json=payload))
    with pytest.raises(GatewayError) as excinfo:
        await gw.generate_structured(request())
    await gw.aclose()
    assert (excinfo.value.reason, excinfo.value.retryable) == (reason, retryable)


async def test_thought_parts_are_ignored_and_missing_usage_counts_zero() -> None:
    payload = {
        "candidates": [
            {"content": {"parts": [{"text": "reasoning", "thought": True}, {"text": '{"b": 2}'}]}}
        ]
    }
    gw = gateway(lambda req: httpx.Response(200, json=payload))
    response = await gw.generate_structured(request())
    await gw.aclose()
    assert response.data == {"b": 2}
    assert (response.usage.input_tokens, response.usage.output_tokens) == (0, 0)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("down"), "network_error"),
    ],
)
async def test_transport_failures_are_retryable(error: Exception, reason: str) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise error

    gw = gateway(handler)
    with pytest.raises(GatewayError) as excinfo:
        await gw.generate_structured(request())
    await gw.aclose()
    assert (excinfo.value.reason, excinfo.value.retryable) == (reason, True)


async def test_a_model_id_that_could_alter_the_url_is_refused_before_any_call() -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=ok_payload())

    gw = gateway(handler)
    for bad in ("a/b", "x?y=1", "", "m" * 65):
        with pytest.raises(GatewayError):
            await gw.generate_structured(request(model_id=bad))
    await gw.aclose()
    assert calls == []


async def test_an_image_without_bytes_is_a_bad_request() -> None:
    gw = gateway(lambda req: httpx.Response(200, json=ok_payload()))
    with pytest.raises(GatewayError) as excinfo:
        await gw.generate_structured(request(images=(object(),)))
    await gw.aclose()
    assert excinfo.value.reason == "bad_request"
