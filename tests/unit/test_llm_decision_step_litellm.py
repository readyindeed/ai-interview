"""The decision step through the real LiteLLM 1.111.0, against a loopback server (REA-70).

The REA-40 spike fixtures (``tests/fixtures/llm_tools/``, hand-built OpenAI wire
format, no recorded data) are served by ``tests/fake_openai.py``. The real
adapters send to it because their fixed API base is pointed at the loopback
address for the test; everything else (model prefix, options, LiteLLM's
request building and response parsing, the gateway) is the production path.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import structlog

from app.interview.domain.decision import InterviewDecision
from app.llm.adapters import baseten as baseten_module
from app.llm.adapters import litellm_common
from app.llm.adapters import openai as openai_module
from app.llm.adapters.baseten import BasetenAdapter
from app.llm.contracts import (
    AttemptRecord,
    ChatMessage,
    DecisionStep,
    LlmRequest,
    ModelCapabilities,
    ModelConfig,
    NormalizedToolCall,
    PromptRef,
    StructuredOutput,
    ToolDefinition,
    Usage,
)
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway
from app.llm.structured import strict_json_schema
from tests.fake_openai import FakeOpenAI, Reply, completion_body, error_reply
from tests.unit.test_llm_litellm import BASETEN, FAKE_KEY, OPENAI, ProviderCase

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "llm_tools"
PROMPT = PromptRef(prompt_id="decision", prompt_version="2", prompt_sha256="0" * 64)
TOOL = ToolDefinition(
    name="estimate_capacity",
    description="Deterministic capacity arithmetic.",
    parameters={
        "type": "object",
        "properties": {"daily_active_users": {"type": "integer"}},
        "required": ["daily_active_users"],
        "additionalProperties": False,
    },
)
FIXTURE_CALL_1 = NormalizedToolCall(
    id="call_fixture_1",
    name="estimate_capacity",
    arguments_raw=(
        '{"daily_active_users":50000000,"reads_per_user_per_day":20,'
        '"writes_per_user_per_day":2,"avg_read_response_bytes":2000,'
        '"avg_write_payload_bytes":500,"retention_days":1825,"replication_factor":3,'
        '"peak_to_average_ratio":null}'
    ),
)


def fixture(name: str) -> dict[str, Any]:
    body: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body.pop("_comment")
    return body


@pytest.fixture(params=[OPENAI, BASETEN], ids=lambda case: case.name)
def provider(request: pytest.FixtureRequest) -> ProviderCase:
    case: ProviderCase = request.param
    return case


def gateway_for(
    provider: ProviderCase,
    server: FakeOpenAI,
    monkeypatch: pytest.MonkeyPatch,
    *,
    key: str = FAKE_KEY,
    records: list[AttemptRecord] | None = None,
) -> LlmGateway:
    """The real adapter and gateway, with the adapter's fixed base on the loopback server."""
    monkeypatch.setattr(openai_module, "OPENAI_API_BASE", server.api_base)
    monkeypatch.setattr(baseten_module, "BASETEN_API_BASE", server.api_base)

    async def recorder(record: AttemptRecord) -> None:
        if records is not None:
            records.append(record)

    async def no_sleep(seconds: float) -> None:
        return None

    return LlmGateway(
        provider.name,
        provider.adapter(key),
        model_config=ModelConfig.single(provider.model),
        recorder=recorder,
        sleep=no_sleep,
    )


async def run_step(
    gateway: LlmGateway,
    *,
    tools: list[ToolDefinition] | None = None,
    messages: list[ChatMessage] | None = None,
) -> DecisionStep[InterviewDecision]:
    request = gateway.build_request(
        task="decision",
        messages=messages or [ChatMessage(role="user", content="numbers: 50M DAU")],
        prompt_ref=PROMPT,
    )
    return await gateway.invoke_decision_step(
        request, InterviewDecision, tools=[TOOL] if tools is None else tools
    )


# --- The T02 fixtures, end to end ----------------------------------------------------------


async def test_tool_call_fixture(provider: ProviderCase, monkeypatch: pytest.MonkeyPatch) -> None:
    records: list[AttemptRecord] = []
    with FakeOpenAI(Reply(body=fixture("tool_call"))) as server:
        result = await run_step(gateway_for(provider, server, monkeypatch, records=records))
    assert result.tool_calls == (FIXTURE_CALL_1,)
    assert result.decision is None
    (record,) = records
    # As the provider reported it: the tool definitions' tokens are inside input_tokens.
    assert record.usage == Usage(
        input_tokens=812,
        output_tokens=64,
        total_tokens=876,
        cached_input_tokens=0,
        reasoning_tokens=0,
    )
    assert record.model_reported == "fixture-model"


async def test_decision_fixture(provider: ProviderCase, monkeypatch: pytest.MonkeyPatch) -> None:
    with FakeOpenAI(Reply(body=fixture("decision"))) as server:
        result = await run_step(gateway_for(provider, server, monkeypatch))
    assert result.decision is not None
    assert result.decision.focus_item_id == "cap_traffic"
    assert result.tool_calls == ()


async def test_baseten_offered_tools_do_not_imply_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REA-168: the actual LiteLLM wire and recorded metadata agree; no paid call."""
    records: list[AttemptRecord] = []
    with FakeOpenAI(Reply(body=fixture("decision"))) as server:
        result = await run_step(gateway_for(BASETEN, server, monkeypatch, records=records))
    (sent,) = server.requests
    assert [t["function"]["name"] for t in sent["tools"]] == ["estimate_capacity"]
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert "tool_choice" not in sent
    assert result.decision is not None and result.tool_calls == ()
    assert len(records) == 1
    assert records[0].params.tools_offered == 1


async def test_mixed_fixture_the_tool_call_wins(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeOpenAI(Reply(body=fixture("mixed"))) as server:
        result = await run_step(gateway_for(provider, server, monkeypatch))
    assert result.tool_calls == (FIXTURE_CALL_1,)
    assert result.decision is None


async def test_malformed_arguments_fixture_keeps_them_raw(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeOpenAI(Reply(body=fixture("malformed_arguments"))) as server:
        result = await run_step(gateway_for(provider, server, monkeypatch))
    (call,) = result.tool_calls
    assert call.arguments_raw == '{"daily_active_users":50000000,"reads_per_user_per_day":2'


async def test_two_tool_calls_fixture_keeps_both_in_order(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeOpenAI(Reply(body=fixture("two_tool_calls"))) as server:
        result = await run_step(gateway_for(provider, server, monkeypatch))
    assert [call.id for call in result.tool_calls] == ["call_fixture_1", "call_fixture_2"]


async def test_an_invalid_decision_is_decision_invalid(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = completion_body('{"intent": "answer"}')
    with FakeOpenAI(Reply(body=body), Reply(body=fixture("decision"))) as server:
        with pytest.raises(LlmError) as raised:
            await run_step(gateway_for(provider, server, monkeypatch))
        assert len(server.requests) == 1, "no repair call"
    assert raised.value.code == "decision_invalid"


# --- Request shape --------------------------------------------------------------------------


async def test_a_step_with_tools_sends_them_with_the_schema(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeOpenAI(Reply(body=fixture("tool_call"))) as server:
        await run_step(gateway_for(provider, server, monkeypatch))
    (sent,) = server.requests
    assert sent["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "estimate_capacity",
                "description": "Deterministic capacity arithmetic.",
                "parameters": TOOL.parameters,
                "strict": True,
            },
        }
    ]
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["name"] == "InterviewDecision"
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert "tool_choice" not in sent, "D4: the model decides (auto)"
    assert sent.get("stream") in (None, False)


async def test_a_step_without_tools_sends_no_tools_key_but_the_schema(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeOpenAI(Reply(body=fixture("decision"))) as server:
        await run_step(gateway_for(provider, server, monkeypatch), tools=[])
    (sent,) = server.requests
    assert "tools" not in sent
    assert "parallel_tool_calls" not in sent
    assert sent["response_format"]["json_schema"]["strict"] is True


@pytest.mark.parametrize(
    ("case", "flag_sent"),
    [(OPENAI, True), (BASETEN, False)],
    ids=["openai_verified", "baseten_unverified"],
)
async def test_parallel_tool_calls_is_sent_only_where_the_map_verifies_it(
    case: ProviderCase, flag_sent: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REA-70 S1 (D4 read literally). The pinned map has the flag for
    ``gpt-5.4-mini`` and no value for the Baseten default model (REA-40)."""
    with FakeOpenAI(Reply(body=fixture("tool_call"))) as server:
        await run_step(gateway_for(case, server, monkeypatch))
    (sent,) = server.requests
    if flag_sent:
        assert sent["parallel_tool_calls"] is False
    else:
        assert "parallel_tool_calls" not in sent


async def test_baseten_allows_the_parallel_flag_only_when_it_is_sent() -> None:
    """REA-39 L4: LiteLLM refuses ``parallel_tool_calls`` for ``baseten/`` unless allowed."""
    request = _step_request(BASETEN)
    with_flag = request.model_copy(update={"tools": [TOOL], "parallel_tool_calls": False})
    assert BasetenAdapter.call_options(request)["allowed_openai_params"] == ["max_retries"]
    assert BasetenAdapter.call_options(with_flag)["allowed_openai_params"] == [
        "max_retries",
        "parallel_tool_calls",
    ]


async def test_baseten_forwards_the_parallel_flag_through_litellm_when_allowed() -> None:
    """If a later map verifies the flag for a Baseten model, the call still goes out."""
    request = _step_request(BASETEN).model_copy(
        update={"tools": [TOOL], "parallel_tool_calls": False}
    )
    with FakeOpenAI(Reply(body=fixture("tool_call"))) as server:
        result = await litellm_common.complete_decision_step(
            model=BASETEN.litellm_model,
            request=request,
            output=_output(),
            api_key=FAKE_KEY,
            api_base=server.api_base,
            options=BasetenAdapter.call_options(request),
        )
    assert server.requests[0]["parallel_tool_calls"] is False
    assert result.tool_calls == [FIXTURE_CALL_1]
    assert result.finish_reason == "tool_calls"


async def test_tool_messages_go_out_in_the_openai_wire_format(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second iteration (T07): the model's call, then its result, by call id."""
    messages = [
        ChatMessage(role="system", content="decide"),
        ChatMessage(role="user", content="numbers"),
        ChatMessage(role="assistant", content="", tool_calls=[FIXTURE_CALL_1]),
        ChatMessage(role="tool", content='{"ok":true}', tool_call_id="call_fixture_1"),
    ]
    with FakeOpenAI(Reply(body=fixture("decision"))) as server:
        await run_step(gateway_for(provider, server, monkeypatch), messages=messages)
    sent = server.requests[0]["messages"]
    assert sent[:2] == [
        {"role": "system", "content": "decide"},
        {"role": "user", "content": "numbers"},
    ]
    assert sent[2]["role"] == "assistant"
    assert sent[2].get("content") in (None, "")
    assert sent[2]["tool_calls"] == [
        {
            "id": "call_fixture_1",
            "type": "function",
            "function": {"name": "estimate_capacity", "arguments": FIXTURE_CALL_1.arguments_raw},
        }
    ]
    assert sent[3] == {"role": "tool", "content": '{"ok":true}', "tool_call_id": "call_fixture_1"}


def test_plain_messages_keep_their_wire_shape() -> None:
    """Every M01-M04 call: only ``role`` and ``content``, nothing new on the wire."""
    wire = litellm_common.wire_messages(
        [ChatMessage(role="user", content="hi"), ChatMessage(role="assistant", content="yo")]
    )
    assert wire == [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}]


# --- Capabilities from the local map ---------------------------------------------------------


def test_the_default_models_capabilities_in_the_pinned_map() -> None:
    """M07 A1 (was ``verified`` from the map, REA-40): the records and the pinned map.
    The parallel flag keeps its REA-70 behaviour: OpenAI's map says yes
    (``unverified``, sent), Baseten's says nothing (``unknown``, not sent)."""
    assert OPENAI.adapter().model_capabilities(OPENAI.model) == ModelCapabilities(
        structured_output="unverified",
        tool_calling="unverified",
        tools_with_structured_output="unverified",
        streaming="unverified",
        streaming_usage="unknown",
        cost_known="unverified",
        parallel_tool_calls="unverified",
    )
    assert BASETEN.adapter().model_capabilities(BASETEN.model) == ModelCapabilities(
        structured_output="unverified",
        tool_calling="unverified",
        tools_with_structured_output="unverified",
        streaming="unverified",
        streaming_usage="unverified",
        cost_known="unverified",
        parallel_tool_calls="unknown",
    )


@pytest.mark.parametrize(
    ("value", "status"),
    # M07 A1 (was verified / unsupported / unverified / unverified).
    [(True, "unverified"), (False, "unknown"), (None, "unknown"), ("yes", "unknown")],
)
def test_a_map_value_gives_an_a1_status(
    monkeypatch: pytest.MonkeyPatch, value: object, status: str
) -> None:
    info = {
        "supports_function_calling": value,
        "supports_parallel_function_calling": value,
        "supports_response_schema": value,
    }
    monkeypatch.setattr(litellm_common.litellm, "get_model_info", lambda model: info)
    # A model without capability records, so only the map speaks.
    capabilities = OPENAI.adapter().model_capabilities("model-without-records")
    read = (
        capabilities.tool_calling,
        capabilities.parallel_tool_calls,
        capabilities.structured_output,
    )
    assert set(read) == {status}


def test_a_model_missing_from_the_map_is_unknown_everywhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M07 A1 (was ``unverified``): no data is ``unknown``, never incompatible. One
    reading serves every check, so structured output and tools cannot disagree."""

    def unknown(model: str) -> dict[str, Any]:
        raise Exception("not mapped")

    monkeypatch.setattr(litellm_common.litellm, "get_model_info", unknown)
    capabilities = OPENAI.adapter().model_capabilities("model-without-records")
    assert set(capabilities.statuses().values()) == {"unknown"}


# --- Retries, keys and logs -------------------------------------------------------------------


async def test_a_transient_error_then_success_is_two_requests_and_one_step(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    records: list[AttemptRecord] = []
    replies = (error_reply(503, "overloaded"), Reply(body=fixture("tool_call")))
    with FakeOpenAI(*replies) as server:
        result = await run_step(gateway_for(provider, server, monkeypatch, records=records))
        assert len(server.requests) == 2, "one per gateway attempt: no SDK retries"
    assert result.tool_calls == (FIXTURE_CALL_1,)
    assert [(r.attempt, r.status) for r in records] == [(1, "failed"), (2, "succeeded")]


SENTINEL_KEY = "sk-SENTINEL-key-5e1d0000000000000000"  # synthetic


async def test_neither_the_key_nor_raw_arguments_reach_the_logs(
    provider: ProviderCase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    records: list[AttemptRecord] = []
    replies = (
        error_reply(503, "overloaded"),
        Reply(body=fixture("malformed_arguments")),
        error_reply(401, "invalid_api_key"),
    )
    with FakeOpenAI(*replies) as server, structlog.testing.capture_logs() as logs:
        gateway = gateway_for(provider, server, monkeypatch, key=SENTINEL_KEY, records=records)
        await run_step(gateway)
        with pytest.raises(LlmError):
            await run_step(gateway)
    message = fixture("malformed_arguments")["choices"][0]["message"]
    arguments = message["tool_calls"][0]["function"]["arguments"]
    captured = repr(logs) + caplog.text + repr(records)
    assert SENTINEL_KEY not in captured
    assert arguments not in captured
    assert "50000000" not in captured


# --- Helpers ----------------------------------------------------------------------------------


def _output() -> StructuredOutput:
    return StructuredOutput(
        name="InterviewDecision", json_schema=strict_json_schema(InterviewDecision)
    )


def _step_request(case: ProviderCase) -> LlmRequest:
    return LlmRequest(
        provider=case.name,
        model=case.model,
        messages=[ChatMessage(role="user", content="hi")],
        task="decision",
        profile="fast",
        max_output_tokens=1024,
        prompt_ref=PROMPT,
    )
