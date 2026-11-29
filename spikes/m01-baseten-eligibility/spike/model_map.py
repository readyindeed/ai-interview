"""Read one model's entry from LiteLLM's bundled model and cost map.

Needs the offline environment (``spike.offline_env``) before ``import litellm``,
so the bundled map is used and nothing is fetched.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import litellm

_PER_MTOK = Decimal(1_000_000)


@dataclass(frozen=True)
class MapFacts:
    litellm_model: str
    in_map: bool
    max_input_tokens: int | None
    max_output_tokens: int | None
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    cached_input_usd_per_mtok: Decimal | None
    supports_function_calling: bool | None
    supports_response_schema: bool | None
    supports_reasoning: bool | None
    supports_parallel_function_calling: bool | None
    map_deprecation_date: str | None

    def estimate_cost_usd(
        self, input_tokens: int, output_tokens: int, *, cached_input_tokens: int = 0
    ) -> Decimal | None:
        """List-price estimate; ``None`` when the map has no price.

        Cached input tokens (part of ``input_tokens``) use the cached rate when
        the map has one, otherwise the input rate.
        """
        if self.input_usd_per_mtok is None or self.output_usd_per_mtok is None:
            return None
        cached_rate = self.cached_input_usd_per_mtok or self.input_usd_per_mtok
        uncached = input_tokens - cached_input_tokens
        return (
            self.input_usd_per_mtok * uncached
            + cached_rate * cached_input_tokens
            + self.output_usd_per_mtok * output_tokens
        ) / _PER_MTOK


def _per_mtok(per_token: Any) -> Decimal | None:
    if per_token is None:
        return None
    # str() keeps the map's own decimal digits (3e-07 → 0.3, not 0.29999...).
    return (Decimal(str(per_token)) * _PER_MTOK).normalize()


def _raw_entry(litellm_model: str) -> dict[str, Any] | None:
    # get_model_info drops keys it does not model (deprecation_date), so the
    # raw map entry is read as well.
    entry = litellm.model_cost.get(litellm_model)
    return dict(entry) if isinstance(entry, dict) else None


def inspect_model(litellm_model: str) -> MapFacts:
    raw = _raw_entry(litellm_model)
    try:
        info: dict[str, Any] = dict(litellm.get_model_info(litellm_model))
    except Exception:  # LiteLLM raises a bare Exception for unmapped models.
        info = {}
    if raw is None and not info:
        return MapFacts(litellm_model, False, *([None] * 10))
    return MapFacts(
        litellm_model=litellm_model,
        in_map=True,
        max_input_tokens=info.get("max_input_tokens"),
        max_output_tokens=info.get("max_output_tokens"),
        input_usd_per_mtok=_per_mtok(info.get("input_cost_per_token")),
        output_usd_per_mtok=_per_mtok(info.get("output_cost_per_token")),
        cached_input_usd_per_mtok=_per_mtok(info.get("cache_read_input_token_cost")),
        supports_function_calling=info.get("supports_function_calling"),
        supports_response_schema=info.get("supports_response_schema"),
        supports_reasoning=info.get("supports_reasoning"),
        supports_parallel_function_calling=info.get("supports_parallel_function_calling"),
        map_deprecation_date=(raw or {}).get("deprecation_date"),
    )
