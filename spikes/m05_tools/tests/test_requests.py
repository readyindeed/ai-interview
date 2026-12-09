"""What LiteLLM 1.111.0 puts on the wire for the M05 decision call (keyless).

Every call goes to a loopback fake (``spike.fake_server``), so these tests prove
LiteLLM's side only: which arguments it forwards, drops or refuses. Whether a
provider accepts them needs the paid smoke.
"""

import pytest
from litellm.exceptions import UnsupportedParamsError

from spike.calls import (
    DECISION_SCHEMA_NAME,
    ESTIMATE_CAPACITY_TOOL,
    decision_call_kwargs,
    finalization_messages,
    run_call,
)
from spike.fake_server import FakeServer, load_fixture
from spike.prompts import TWO_ESTIMATES
from spike.targets import TARGETS

KEY = "sk-test-not-a-real-key"


@pytest.mark.parametrize("provider", ["openai", "baseten"])
async def test_tools_response_format_and_parallel_false_go_out_together(provider: str) -> None:
    target = TARGETS[provider]
    with FakeServer(load_fixture("tool_call")) as server:
        kwargs = decision_call_kwargs(
            target, TWO_ESTIMATES, api_key=KEY, api_base=server.api_base, tools=True
        )
        await run_call(kwargs)
    [body] = server.requests
    assert body["model"] == target.model  # LiteLLM strips the provider prefix
    assert body["tools"] == [ESTIMATE_CAPACITY_TOOL]
    assert body["tool_choice"] == "auto"
    assert body["parallel_tool_calls"] is False
    response_format = body["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == DECISION_SCHEMA_NAME
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"]["additionalProperties"] is False
    # Retries are off in LiteLLM and in the SDK: never on the wire either.
    assert "max_retries" not in body and "num_retries" not in body
    assert "allowed_openai_params" not in body


async def test_baseten_refuses_parallel_tool_calls_unless_allowed() -> None:
    """REA-39 L4, still true with tools and response_format together."""
    target = TARGETS["baseten"]
    with FakeServer(load_fixture("tool_call")) as server:
        kwargs = decision_call_kwargs(
            target, TWO_ESTIMATES, api_key=KEY, api_base=server.api_base, tools=True
        )
        kwargs["allowed_openai_params"] = ["max_retries"]
        with pytest.raises(UnsupportedParamsError):
            await run_call(kwargs)
    assert server.requests == []  # refused before anything was sent


async def test_openai_needs_no_allowance_for_parallel_tool_calls() -> None:
    target = TARGETS["openai"]
    kwargs = decision_call_kwargs(target, TWO_ESTIMATES, api_key=KEY, api_base="x", tools=True)
    assert "allowed_openai_params" not in kwargs


@pytest.mark.parametrize("provider", ["openai", "baseten"])
async def test_forced_tool_choice_is_forwarded_unchanged(provider: str) -> None:
    forced = {"type": "function", "function": {"name": "estimate_capacity"}}
    with FakeServer(load_fixture("tool_call")) as server:
        kwargs = decision_call_kwargs(
            TARGETS[provider],
            TWO_ESTIMATES,
            api_key=KEY,
            api_base=server.api_base,
            tools=True,
            tool_choice=forced,
        )
        await run_call(kwargs)
    assert server.requests[0]["tool_choice"] == forced


@pytest.mark.parametrize("provider", ["openai", "baseten"])
async def test_a_call_without_tools_sends_no_tool_arguments(provider: str) -> None:
    with FakeServer(load_fixture("decision")) as server:
        kwargs = decision_call_kwargs(
            TARGETS[provider], TWO_ESTIMATES, api_key=KEY, api_base=server.api_base, tools=False
        )
        await run_call(kwargs)
    [body] = server.requests
    assert "tools" not in body
    assert "tool_choice" not in body
    assert "parallel_tool_calls" not in body
    assert body["response_format"]["json_schema"]["name"] == DECISION_SCHEMA_NAME


@pytest.mark.parametrize("provider", ["openai", "baseten"])
async def test_the_finalization_call_keeps_tool_messages_without_tools(provider: str) -> None:
    """D13: tool result messages, no ``tools``. LiteLLM must not drop or rewrite them."""
    call = {"id": "call_abc", "name": "estimate_capacity", "arguments_raw": '{"x": 1}'}
    messages = finalization_messages(TWO_ESTIMATES, call)
    with FakeServer(load_fixture("decision")) as server:
        kwargs = decision_call_kwargs(
            TARGETS[provider], messages, api_key=KEY, api_base=server.api_base, tools=False
        )
        await run_call(kwargs)
    [body] = server.requests
    assert "tools" not in body
    sent = body["messages"]
    assert sent[-2]["role"] == "assistant"
    assert sent[-2]["tool_calls"][0]["id"] == "call_abc"
    assert sent[-2]["tool_calls"][0]["function"]["arguments"] == '{"x": 1}'
    assert sent[-1]["role"] == "tool"
    assert sent[-1]["tool_call_id"] == "call_abc"
    assert sent[-1]["content"].startswith('{"ok":true')
    assert sent[-1]["content"] == messages[-1]["content"]
