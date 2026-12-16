"""Deterministic gateway for tests and offline development. Never touches the network."""

import copy
from collections.abc import Callable, Sequence
from typing import Any

from app.ai.gateway import GatewayError, StructuredRequest, StructuredResponse
from app.domain.ai import Usage

Scripted = dict[str, Any] | Exception


class FakeGateway:
    """Returns scripted responses in order, or the result of a handler, and records requests."""

    def __init__(
        self,
        responses: Sequence[Scripted] | None = None,
        *,
        handler: Callable[[StructuredRequest], dict[str, Any]] | None = None,
        usage: Usage | None = None,
    ) -> None:
        self._queue: list[Scripted] = list(responses) if responses is not None else []
        self._handler = handler
        self._usage = usage if usage is not None else Usage(input_tokens=100, output_tokens=50)
        self.requests: list[StructuredRequest] = []

    async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
        self.requests.append(request)
        if self._handler is not None:
            data = self._handler(request)
        elif self._queue:
            item = self._queue.pop(0)
            if isinstance(item, Exception):
                raise item
            data = item
        else:
            raise GatewayError("fake_gateway_exhausted")
        return StructuredResponse(
            data=copy.deepcopy(data),
            usage=self._usage,
            model_id=request.model_id,
            latency_ms=1,
            finish_reason="stop",
        )
