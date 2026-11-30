"""Cost estimate of one attempt from its reported usage (M01 D13).

The rule is the provider's billing shape as LiteLLM's local cost map describes it:

    (input - cached) * input price + cached * cached price + output * output price

* ``input_tokens`` already contains the cached input tokens (OpenAI and Baseten
  both report them that way), so cached tokens are moved to their own rate, not
  added. Without a cached-input price the input price applies to them too.
* ``output_tokens`` already contains the reasoning tokens (REA-39), so reasoning
  is not added again.

Unknown is never zero: no price, no usage, or a missing input, output or cached
count gives ``None``. A provider that reports no cached count leaves the split
unknown, so the cost is unknown too (decided on REA-74, 2026-11-30).

The result is rounded half up to six decimals, the scale of
``llm_calls.estimated_cost_usd`` (``numeric(12,6)``), so the stored row and the
``usage_updated`` event carry the same value.

Alternative considered: ``litellm.cost_per_token``. It returns 0.0 for some
models it does not know and hides the formula; the explicit arithmetic here is
testable without LiteLLM and fits fake mode, where LiteLLM is never imported.
"""

from decimal import ROUND_HALF_UP, Decimal

from app.llm.contracts import ModelPricing, Usage

COST_QUANTUM = Decimal("0.000001")


def estimate_cost(usage: Usage | None, pricing: ModelPricing | None) -> Decimal | None:
    if usage is None or pricing is None:
        return None
    input_tokens = usage.input_tokens
    output_tokens = usage.output_tokens
    cached_tokens = usage.cached_input_tokens
    if input_tokens is None or output_tokens is None or cached_tokens is None:
        return None
    if cached_tokens > input_tokens:
        return None  # inconsistent report: the split cannot be trusted
    cached_price = pricing.cached_input_per_token
    if cached_price is None:
        cached_price = pricing.input_per_token
    cost = (
        (input_tokens - cached_tokens) * pricing.input_per_token
        + cached_tokens * cached_price
        + output_tokens * pricing.output_per_token
    )
    return cost.quantize(COST_QUANTUM, rounding=ROUND_HALF_UP)
