"""Check 7: nothing is registered to receive call data after import."""

import langchain_litellm  # noqa: F401  # imported for its side effects on litellm
import litellm
import pytest
from langsmith import utils as langsmith_utils

CALLBACK_LISTS = (
    "callbacks",
    "success_callback",
    "failure_callback",
    "input_callback",
    "service_callback",
    "_async_success_callback",
    "_async_failure_callback",
    "_async_input_callback",
)


@pytest.mark.parametrize("name", CALLBACK_LISTS)
def test_litellm_callback_list_is_empty(name: str) -> None:
    value = getattr(litellm, name)
    print(f"EVIDENCE litellm.{name} = {value!r}")
    assert value == []


def test_langsmith_tracing_is_disabled() -> None:
    assert langsmith_utils.tracing_is_enabled() is False
