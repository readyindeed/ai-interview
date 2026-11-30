"""Cost estimate of one attempt (M01 D13, REA-74).

Unknown is never zero: any missing input (usage, a token count, the price)
gives ``None``. A known zero usage gives a known zero cost.
"""

from decimal import Decimal

import pytest

from app.llm.contracts import ModelPricing, Usage
from app.llm.usage import estimate_cost

# gpt-5.4-mini in LiteLLM's local map (D11): $0.75 / $0.075 cached / $4.50 per 1M tokens.
PRICING = ModelPricing(
    input_per_token=Decimal("7.5E-7"),
    cached_input_per_token=Decimal("7.5E-8"),
    output_per_token=Decimal("4.5E-6"),
    source="test-prices",
)


def usage(**values: int | None) -> Usage:
    base: dict[str, int | None] = {"input_tokens": 1000, "output_tokens": 200}
    base["cached_input_tokens"] = 0
    base.update(values)
    return Usage(**base)


def test_input_and_output_are_priced_at_their_rates() -> None:
    # 1000 * 0.75e-6 + 200 * 4.5e-6 = 0.00075 + 0.0009
    assert estimate_cost(usage(), PRICING) == Decimal("0.001650")


def test_cached_input_uses_the_cached_rate() -> None:
    # 600 * 0.75e-6 + 400 * 0.075e-6 + 200 * 4.5e-6 = 0.00045 + 0.00003 + 0.0009
    assert estimate_cost(usage(cached_input_tokens=400), PRICING) == Decimal("0.001380")


def test_cached_input_falls_back_to_the_input_rate_without_a_cached_price() -> None:
    pricing = PRICING.model_copy(update={"cached_input_per_token": None})
    assert estimate_cost(usage(cached_input_tokens=400), pricing) == Decimal("0.001650")


def test_reasoning_tokens_are_already_part_of_the_output() -> None:
    assert estimate_cost(usage(reasoning_tokens=150), PRICING) == Decimal("0.001650")


def test_the_cost_is_rounded_to_the_column_scale() -> None:
    # 412 * 0.75e-6 + 15 * 4.5e-6 = 0.0003765 -> numeric(12,6), half up
    cost = estimate_cost(usage(input_tokens=412, output_tokens=15), PRICING)
    assert cost == Decimal("0.000377")
    assert cost is not None and cost.as_tuple().exponent == -6


def test_known_zero_usage_is_a_known_zero_cost() -> None:
    assert estimate_cost(usage(input_tokens=0, output_tokens=0), PRICING) == Decimal("0")


def test_an_unpriced_model_has_no_cost() -> None:
    assert estimate_cost(usage(), None) is None


def test_no_usage_has_no_cost() -> None:
    assert estimate_cost(None, PRICING) is None


@pytest.mark.parametrize("missing", ["input_tokens", "output_tokens", "cached_input_tokens"])
def test_a_missing_count_has_no_cost(missing: str) -> None:
    assert estimate_cost(usage(**{missing: None}), PRICING) is None


def test_more_cached_than_input_tokens_is_inconsistent_and_has_no_cost() -> None:
    assert estimate_cost(usage(input_tokens=10, cached_input_tokens=11), PRICING) is None
