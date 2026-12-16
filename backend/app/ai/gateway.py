"""Model gateway interface. Model output is untrusted data: callers must validate it.

Invariants for every implementation:
- Request text and images are never logged; only sizes, ids and usage may be.
- Temperature is fixed at zero; the response must be valid JSON for the supplied schema.
- No call is made while a database transaction is open (callers' responsibility).
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.domain.ai import Usage


@dataclass(frozen=True)
class ImagePart:
    """An image sent to a vision-capable model."""

    mime: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class StructuredRequest:
    """One structured-output request. `purpose` is a short label such as 'invoice.extract'."""

    purpose: str
    model_id: str
    system: str
    text: str
    images: tuple[ImagePart, ...]
    json_schema: dict[str, Any]
    max_output_tokens: int


@dataclass(frozen=True)
class StructuredResponse:
    """Parsed model output plus the usage needed for cost tracking."""

    data: dict[str, Any]
    usage: Usage
    model_id: str
    latency_ms: int
    finish_reason: str


class GatewayError(Exception):
    """A model call failed. `reason` is a short safe code; never include prompt text."""

    def __init__(self, reason: str, *, retryable: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


class ModelGateway(Protocol):
    """Anything that can answer a structured request."""

    async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
        """Return parsed JSON for the request or raise GatewayError."""
        ...
