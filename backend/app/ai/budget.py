"""Budget guard around any ModelGateway.

The guard refuses a call before it is made when the month's spend plus the worst-case cost
would exceed the cap. Known limitation: concurrent calls can each pass the check and overshoot
slightly; a reservation scheme is deferred (recorded as debt).
"""

from collections.abc import Awaitable, Callable

from app.ai.gateway import ModelGateway, StructuredRequest, StructuredResponse
from app.domain.ai import (
    ModelPrice,
    check_budget,
    estimate_max_cost_micro_usd,
    rough_input_tokens,
)


class BudgetedGateway:
    """Wraps a gateway and enforces the monthly cap using a spend lookup supplied by the caller."""

    def __init__(
        self,
        inner: ModelGateway,
        *,
        price: ModelPrice,
        cap_micro_usd: int,
        spent_micro_usd: Callable[[], Awaitable[int]],
    ) -> None:
        self._inner = inner
        self._price = price
        self._cap = cap_micro_usd
        self._spent = spent_micro_usd

    async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
        input_tokens = rough_input_tokens(
            len(request.system) + len(request.text),
            len(request.images),
        )
        estimate = estimate_max_cost_micro_usd(
            input_tokens,
            request.max_output_tokens,
            self._price,
        )
        check_budget(
            spent_micro_usd=await self._spent(),
            estimated_micro_usd=estimate,
            cap_micro_usd=self._cap,
        )
        return await self._inner.generate_structured(request)
