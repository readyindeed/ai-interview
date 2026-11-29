"""What LiteLLM 1.111.0's local model and cost map says about each candidate.

Keyless and offline: ``get_model_info`` and ``cost_per_token`` read the bundled
JSON (``LITELLM_LOCAL_MODEL_COST_MAP=True``).
"""

from decimal import Decimal

import pytest

from spike.candidates import CANDIDATES, Candidate
from spike.model_map import MapFacts, inspect_model


def test_known_candidate_reads_window_pricing_and_flags() -> None:
    facts = inspect_model("baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017")
    assert facts == MapFacts(
        litellm_model="baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017",
        in_map=True,
        max_input_tokens=1_048_576,
        max_output_tokens=262_144,
        input_usd_per_mtok=Decimal("0.3"),
        output_usd_per_mtok=Decimal("1.2"),
        cached_input_usd_per_mtok=Decimal("0.007"),
        supports_function_calling=True,
        supports_response_schema=True,
        supports_reasoning=True,
        supports_parallel_function_calling=None,
        map_deprecation_date=None,
    )


def test_cost_estimate_matches_the_map_price() -> None:
    facts = inspect_model("baseten/zai-org/GLM-5.3-Flash")
    # 1M input + 1M output at $0.15 + $0.50 per 1M.
    assert facts.estimate_cost_usd(1_000_000, 1_000_000) == Decimal("0.65")


def test_cached_input_is_priced_at_the_cached_rate() -> None:
    facts = inspect_model("baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017")
    # 1M input of which 400k cached, no output: 600k x $0.30 + 400k x $0.007.
    assert facts.estimate_cost_usd(1_000_000, 0, cached_input_tokens=400_000) == Decimal("0.1828")


def test_unknown_model_is_reported_not_raised() -> None:
    facts = inspect_model("baseten/deepseek-ai/Does-Not-Exist")
    assert facts.in_map is False
    assert facts.max_input_tokens is None
    assert facts.input_usd_per_mtok is None
    assert facts.estimate_cost_usd(10, 10) is None


@pytest.mark.parametrize("candidate", CANDIDATES, ids=lambda c: c.slug)
def test_every_candidate_is_priced_in_the_local_map(candidate: Candidate) -> None:
    facts = inspect_model(candidate.litellm_model)
    assert facts.in_map, candidate.slug
    assert facts.input_usd_per_mtok is not None
    assert facts.output_usd_per_mtok is not None
    assert facts.max_input_tokens is not None
    assert facts.map_deprecation_date is None
