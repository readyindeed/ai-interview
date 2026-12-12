"""The D1 model ID rule (M07 D1, D7; REA-77)."""

import pytest

from app.llm.model_ids import LITELLM_PROVIDER_PREFIXES, check_model_id


@pytest.mark.parametrize(
    "model",
    ["gpt-5.4-mini", "deepseek-ai/DeepSeek-V4.1-Flash-1017", "a.b:c_d-e", "x" * 128],
)
def test_valid_ids(model: str) -> None:
    assert check_model_id(model) == "ok"


@pytest.mark.parametrize("prefix", sorted(LITELLM_PROVIDER_PREFIXES))
def test_every_litellm_prefix_is_refused_not_stripped(prefix: str) -> None:
    assert check_model_id(f"{prefix}/some-model") == "provider_prefix"
    assert check_model_id(f"{prefix.upper()}/some-model") == "provider_prefix"


def test_the_prefix_list_is_d1s() -> None:
    assert {
        "vertex_ai",
        "bedrock",
        "azure",
        "openai",
        "anthropic",
        "gemini",
        "baseten",
        "openrouter",
    } == LITELLM_PROVIDER_PREFIXES


@pytest.mark.parametrize(
    "model", ["", "has space", "a/b/c", "/leading", "trailing/", "x" * 129, "ü-model", "a\nb"]
)
def test_invalid_ids(model: str) -> None:
    assert check_model_id(model) == "invalid"
