"""How LiteLLM 1.111.0 hands the T06 fixtures back, and how D4 reads them (keyless).

Each fixture is a non-streamed chat completion in OpenAI's wire format (the
Baseten Model API uses the same format). It is served from loopback and read
through ``litellm.acompletion`` for both provider prefixes, so the assertions
are about LiteLLM's parsing, which T06's adapter will sit on.
"""

import json

import pytest
from app.interview.domain.decision import InterviewDecision
from litellm import ModelResponse

from spike.calls import decision_call_kwargs, run_call, summarize
from spike.fake_server import FIXTURE_NAMES, FakeServer, load_fixture
from spike.prompts import TWO_ESTIMATES
from spike.targets import TARGETS

KEY = "sk-test-not-a-real-key"
PROVIDERS = ["openai", "baseten"]


async def _through_litellm(provider: str, fixture: str) -> object:
    with FakeServer(load_fixture(fixture)) as server:
        kwargs = decision_call_kwargs(
            TARGETS[provider], TWO_ESTIMATES, api_key=KEY, api_base=server.api_base, tools=True
        )
        return await run_call(kwargs)


def test_the_t06_fixture_set_is_complete() -> None:
    assert set(FIXTURE_NAMES) == {
        "tool_call",
        "decision",
        "mixed",
        "malformed_arguments",
        "two_tool_calls",
    }


@pytest.mark.parametrize("name", ["decision", "mixed"])
def test_decision_content_in_the_fixtures_is_a_valid_interview_decision(name: str) -> None:
    content = load_fixture(name)["choices"][0]["message"]["content"]
    InterviewDecision.model_validate_json(content)


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_tool_call_response(provider: str) -> None:
    step = summarize(await _through_litellm(provider, "tool_call"))
    assert step.kind == "tool_calls"
    assert step.finish_reason == "tool_calls"
    [call] = step.tool_calls
    assert call.id == "call_fixture_1"
    assert call.name == "estimate_capacity"
    # Arguments stay a JSON string; LiteLLM does not parse them.
    assert call.arguments_type == "str"
    assert call.arguments_json_ok is True
    assert call.arguments_valid is True
    assert step.content_chars == 0
    assert step.decision_valid is None


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_decision_response(provider: str) -> None:
    step = summarize(await _through_litellm(provider, "decision"))
    assert step.kind == "decision"
    assert step.finish_reason == "stop"
    assert step.tool_calls == ()
    assert step.decision_valid is True
    assert step.decision_intent == "answer"


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_mixed_response_keeps_both_and_d4_lets_the_tool_calls_win(provider: str) -> None:
    step = summarize(await _through_litellm(provider, "mixed"))
    assert step.kind == "tool_calls"
    assert len(step.tool_calls) == 1
    assert step.content_chars > 0  # LiteLLM keeps the content ...
    assert step.content_discarded is True  # ... and D4 discards it


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_malformed_arguments_arrive_as_the_raw_string(provider: str) -> None:
    raw = load_fixture("malformed_arguments")["choices"][0]["message"]["tool_calls"][0]
    step = summarize(await _through_litellm(provider, "malformed_arguments"))
    [call] = step.tool_calls
    # No exception, no repair: the broken text is handed through unchanged, so
    # the gateway has to parse it and report ``invalid_arguments`` (D6).
    assert call.arguments_raw == raw["function"]["arguments"]
    assert call.arguments_json_ok is False
    assert call.arguments_valid is False
    assert step.kind == "tool_calls"


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_several_tool_calls_keep_their_order(provider: str) -> None:
    step = summarize(await _through_litellm(provider, "two_tool_calls"))
    assert [c.id for c in step.tool_calls] == ["call_fixture_1", "call_fixture_2"]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_reported_usage_is_read_from_the_provider(provider: str) -> None:
    body = load_fixture("tool_call")
    step = summarize(await _through_litellm(provider, "tool_call"))
    assert step.usage is not None
    assert step.usage.input_tokens == body["usage"]["prompt_tokens"]
    assert step.usage.output_tokens == body["usage"]["completion_tokens"]


def test_invalid_decision_content_is_reported_not_repaired() -> None:
    body = load_fixture("decision")
    body["choices"][0]["message"]["content"] = json.dumps({"intent": "answer"})
    step = summarize(ModelResponse(**body))
    assert step.kind == "invalid"
    assert step.decision_valid is False
