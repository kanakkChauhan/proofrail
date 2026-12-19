"""Gemini gateway over the REST API using httpx (no SDK dependency).

Invariants: the API key travels only in a header and is never logged or placed in an
error; errors carry a reason code, never the response body (it may echo document text);
model output is returned as untrusted data for the caller to validate.
UNVERIFIED against the live API: the `responseJsonSchema` field name. A live call
(evaluation with a key) would show a 400 `bad_request` if it differs.
"""

import base64
import json
import re
import time
from typing import Any

import httpx

from app.ai.gateway import GatewayError, StructuredRequest, StructuredResponse
from app.domain.ai import Usage

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_MODEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _image_part(image: Any) -> dict[str, Any]:
    if isinstance(image, tuple) and len(image) == 2:
        mime, data = image
    else:
        mime = getattr(image, "mime_type", None) or getattr(image, "media_type", None)
        data = (
            getattr(image, "data", None)
            or getattr(image, "content", None)
            or getattr(image, "png_bytes", None)
        )
    if not isinstance(mime, str) or not isinstance(data, bytes | bytearray):
        raise GatewayError("bad_request", retryable=False)
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(bytes(data)).decode()}}


def build_body(request: StructuredRequest) -> dict[str, Any]:
    """Build the generateContent request body."""
    parts: list[dict[str, Any]] = [{"text": request.text}]
    parts.extend(_image_part(image) for image in request.images)
    return {
        "systemInstruction": {"parts": [{"text": request.system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": request.max_output_tokens,
            "responseMimeType": "application/json",
            "responseJsonSchema": request.json_schema,
        },
    }


def _status_error(status: int) -> GatewayError:
    if status == 429:
        return GatewayError("rate_limited", retryable=True)
    if status == 408 or status >= 500:
        return GatewayError("upstream_unavailable", retryable=True)
    if status in (401, 403):
        return GatewayError("auth_failed", retryable=False)
    return GatewayError("bad_request", retryable=False)


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _parse(response: httpx.Response, model_id: str, latency_ms: int) -> StructuredResponse:
    bad = GatewayError("bad_response", retryable=True)
    try:
        payload = response.json()
    except ValueError:
        raise bad from None
    if not isinstance(payload, dict):
        raise bad
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        feedback = payload.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            raise GatewayError("blocked", retryable=False)
        raise GatewayError("empty_response", retryable=True)
    first = candidates[0]
    if not isinstance(first, dict):
        raise bad
    finish = first.get("finishReason")
    if finish == "MAX_TOKENS":
        raise GatewayError("truncated", retryable=False)
    if finish not in (None, "STOP"):
        raise GatewayError("unfinished", retryable=False)
    content = first.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        raise bad
    text = "".join(
        p["text"]
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise bad from None
    meta = payload.get("usageMetadata")
    meta = meta if isinstance(meta, dict) else {}
    usage = Usage(
        input_tokens=_count(meta.get("promptTokenCount")),
        output_tokens=_count(meta.get("candidatesTokenCount"))
        + _count(meta.get("thoughtsTokenCount")),
    )
    return StructuredResponse(
        data=data,
        usage=usage,
        model_id=model_id,
        latency_ms=latency_ms,
        finish_reason="stop",
    )


class GeminiGateway:
    """A ModelGateway backed by the Gemini REST API."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self._client = client
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
        if not _MODEL_RE.fullmatch(request.model_id):
            raise GatewayError("bad_request", retryable=False)
        body = build_body(request)
        url = f"{self._base_url}/models/{request.model_id}:generateContent"
        started = time.perf_counter()
        try:
            response = await self._client.post(
                url, json=body, headers={"x-goog-api-key": self._api_key}
            )
        except httpx.TimeoutException:
            raise GatewayError("timeout", retryable=True) from None
        except httpx.TransportError:
            raise GatewayError("network_error", retryable=True) from None
        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code != 200:
            raise _status_error(response.status_code)
        return _parse(response, request.model_id, latency_ms)
