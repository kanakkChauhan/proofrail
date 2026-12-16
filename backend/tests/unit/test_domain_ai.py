"""Unit tests for pure model cost and budget rules."""

import pytest

from app.domain.ai import (
    ModelPrice,
    Usage,
    check_budget,
    cost_micro_usd,
    estimate_max_cost_micro_usd,
    rough_input_tokens,
)
from app.domain.errors import BudgetExceededError, ErrorCode, ValidationError

PRICE = ModelPrice(input_micro_usd_per_mtok=300_000, output_micro_usd_per_mtok=2_500_000)


def test_cost_is_exact_for_whole_million_tokens() -> None:
    assert cost_micro_usd(Usage(1_000_000, 1_000_000), PRICE) == 2_800_000


def test_cost_rounds_up_never_down() -> None:
    assert cost_micro_usd(Usage(1, 0), PRICE) == 1
    assert cost_micro_usd(Usage(0, 1), PRICE) == 3
    assert cost_micro_usd(Usage(0, 0), PRICE) == 0


def test_cost_rejects_negative_usage() -> None:
    with pytest.raises(ValidationError):
        cost_micro_usd(Usage(-1, 0), PRICE)
    with pytest.raises(ValidationError):
        cost_micro_usd(Usage(0, -1), PRICE)


def test_rough_input_tokens_is_conservative_and_rounds_up() -> None:
    assert rough_input_tokens(0, 0) == 0
    assert rough_input_tokens(1, 0) == 1
    assert rough_input_tokens(9, 0) == 3
    assert rough_input_tokens(10, 0) == 4
    assert rough_input_tokens(0, 2) == 4_000
    with pytest.raises(ValidationError):
        rough_input_tokens(-1, 0)


def test_estimate_uses_the_full_output_allowance() -> None:
    assert estimate_max_cost_micro_usd(1_000_000, 1_000_000, PRICE) == 2_800_000


def test_budget_boundary_is_inclusive_and_over_is_refused() -> None:
    check_budget(spent_micro_usd=900, estimated_micro_usd=100, cap_micro_usd=1_000)
    with pytest.raises(BudgetExceededError) as excinfo:
        check_budget(spent_micro_usd=900, estimated_micro_usd=101, cap_micro_usd=1_000)
    assert excinfo.value.code == ErrorCode.BUDGET_EXCEEDED
    assert excinfo.value.details["cap_micro_usd"] == 1_000


@pytest.mark.parametrize("values", [(-1, 0, 10), (0, -1, 10), (0, 0, -1)])
def test_budget_rejects_negative_values(values: tuple[int, int, int]) -> None:
    spent, estimate, cap = values
    with pytest.raises(ValidationError):
        check_budget(spent_micro_usd=spent, estimated_micro_usd=estimate, cap_micro_usd=cap)
