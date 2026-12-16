"""Pure model-call cost and budget rules (no I/O, no framework imports).

Money is kept in integer micro-USD (1 USD = 1_000_000) so cost arithmetic is exact.
"""

from dataclasses import dataclass

from app.domain.errors import BudgetExceededError, ValidationError

TOKENS_PER_MILLION = 1_000_000
CHARS_PER_TOKEN_ESTIMATE = 3
TOKENS_PER_IMAGE_ESTIMATE = 2_000


@dataclass(frozen=True)
class ModelPrice:
    """Price in micro-USD per million tokens."""

    input_micro_usd_per_mtok: int
    output_micro_usd_per_mtok: int


@dataclass(frozen=True)
class Usage:
    """Token counts reported by a model call."""

    input_tokens: int
    output_tokens: int


def cost_micro_usd(usage: Usage, price: ModelPrice) -> int:
    """Exact cost of a call in micro-USD, rounded up so the ledger never undercounts."""
    if usage.input_tokens < 0 or usage.output_tokens < 0:
        raise ValidationError("Token counts cannot be negative.", details={"reason": "bad_usage"})
    total = (
        usage.input_tokens * price.input_micro_usd_per_mtok
        + usage.output_tokens * price.output_micro_usd_per_mtok
    )
    return -(-total // TOKENS_PER_MILLION)


def rough_input_tokens(text_chars: int, image_count: int) -> int:
    """Deliberately conservative input-token estimate used only for the pre-call budget check."""
    if text_chars < 0 or image_count < 0:
        raise ValidationError("Sizes cannot be negative.", details={"reason": "bad_estimate"})
    text_tokens = -(-text_chars // CHARS_PER_TOKEN_ESTIMATE)
    return text_tokens + image_count * TOKENS_PER_IMAGE_ESTIMATE


def estimate_max_cost_micro_usd(
    input_tokens: int,
    max_output_tokens: int,
    price: ModelPrice,
) -> int:
    """Worst-case cost: the estimated input plus the full output allowance."""
    return cost_micro_usd(Usage(input_tokens, max_output_tokens), price)


def check_budget(*, spent_micro_usd: int, estimated_micro_usd: int, cap_micro_usd: int) -> None:
    """Refuse a call that could push spending past the cap (exactly at the cap is allowed)."""
    if spent_micro_usd < 0 or estimated_micro_usd < 0 or cap_micro_usd < 0:
        raise ValidationError("Budget values cannot be negative.", details={"reason": "bad_budget"})
    if spent_micro_usd + estimated_micro_usd > cap_micro_usd:
        raise BudgetExceededError(
            "Monthly model budget would be exceeded.",
            details={"reason": "monthly_budget", "cap_micro_usd": cap_micro_usd},
        )
