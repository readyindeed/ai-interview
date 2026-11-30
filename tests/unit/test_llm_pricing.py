"""Prices from LiteLLM's local cost map (M01 D13, REA-74), offline.

Both providers: a model in the map is priced with ``pricing_source =
litellm-local@<version>``; a model the map does not know is unpriced (``None``),
never free. Moved here from REA-76.
"""

from decimal import Decimal
from importlib import metadata
from typing import Any

import pytest

from app.config import DEFAULT_BASETEN_MODEL
from app.llm.adapters import litellm_common
from app.llm.adapters.baseten import BasetenAdapter
from app.llm.adapters.openai import OpenAIAdapter
from app.llm.contracts import ModelPricing

SOURCE = f"litellm-local@{metadata.version('litellm')}"


def _no_key() -> str | None:
    return None


def test_the_pricing_source_names_the_litellm_version() -> None:
    assert litellm_common.PRICING_SOURCE == SOURCE
    assert SOURCE.startswith("litellm-local@")


def test_openai_default_model_is_priced_from_the_local_map() -> None:
    assert OpenAIAdapter(key_provider=_no_key).pricing("gpt-5.4-mini") == ModelPricing(
        input_per_token=Decimal("7.5E-7"),
        cached_input_per_token=Decimal("7.5E-8"),
        output_per_token=Decimal("4.5E-6"),
        source=SOURCE,
    )


def test_baseten_default_model_is_priced_from_the_local_map() -> None:
    pricing = BasetenAdapter(key_provider=_no_key).pricing(DEFAULT_BASETEN_MODEL)
    assert pricing is not None
    assert (pricing.input_per_token, pricing.output_per_token) == (
        Decimal("3E-7"),
        Decimal("0.0000012"),
    )
    assert pricing.source == SOURCE


@pytest.mark.parametrize(
    ("adapter", "model"),
    [
        (OpenAIAdapter(key_provider=_no_key), "not-in-the-map"),
        (BasetenAdapter(key_provider=_no_key), "org/not-in-the-map"),
    ],
)
def test_a_model_missing_from_the_map_is_unpriced(adapter: Any, model: str) -> None:
    assert adapter.pricing(model) is None


@pytest.mark.parametrize(
    "info",
    [
        {},
        {"input_cost_per_token": None, "output_cost_per_token": None},
        {"input_cost_per_token": 0.0, "output_cost_per_token": 0.0},
        {"input_cost_per_token": 1e-6},
        {"input_cost_per_token": "1e-6", "output_cost_per_token": 1e-6},
    ],
)
def test_a_map_entry_without_usable_prices_is_unpriced_not_free(
    monkeypatch: pytest.MonkeyPatch, info: dict[str, Any]
) -> None:
    monkeypatch.setattr(litellm_common.litellm, "get_model_info", lambda model: info)
    assert litellm_common.model_pricing("openai/some-model") is None


def test_a_missing_cached_price_stays_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    info = {"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}
    monkeypatch.setattr(litellm_common.litellm, "get_model_info", lambda model: info)
    pricing = litellm_common.model_pricing("openai/some-model")
    assert pricing is not None
    assert pricing.cached_input_per_token is None
