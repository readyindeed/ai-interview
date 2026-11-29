"""How LiteLLM 1.111.0 handles a Baseten Model API stream (keyless).

The calls go to a loopback OpenAI-compatible server. That tests LiteLLM's side
only: what it sends for ``baseten/<model>`` and how it maps the chunks back.
Whether Baseten itself behaves like this is a live-run question.
"""

import json

import litellm
import pytest

from spike.client_probe import StreamSummary, probe_stream
from spike.fake_baseten import FakeBasetenServer, ScriptedStream

MODEL = "baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017"
KEY = "spike-test-key-0123456789"
MESSAGES = [{"role": "user", "content": "Say hello."}]

FULL_USAGE = {
    "prompt_tokens": 12,
    "completion_tokens": 9,
    "total_tokens": 21,
    "prompt_tokens_details": {"cached_tokens": 4},
    "completion_tokens_details": {"reasoning_tokens": 6},
}

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


async def _probe(server: FakeBasetenServer, **extra: object) -> StreamSummary:
    return await probe_stream(
        model=MODEL,
        messages=MESSAGES,
        api_key=KEY,
        api_base=server.base_url,
        max_tokens=1024,
        extra=dict(extra),
    )


async def test_usage_in_final_chunk_without_choices_is_mapped() -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hel", "lo"], usage=FULL_USAGE)) as server:
        summary = await _probe(server)
    assert summary.error is None
    assert summary.content == "Hello"
    assert summary.finish_reason == "stop"
    assert summary.usage is not None
    assert summary.usage.input_tokens == 12
    assert summary.usage.output_tokens == 9
    assert summary.usage.total_tokens == 21
    assert summary.usage.cached_input_tokens == 4
    assert summary.usage.reasoning_tokens == 6
    assert summary.usage_source == "provider"


async def test_usage_on_a_chunk_that_still_has_choices_is_mapped() -> None:
    # LiteLLM issue #28735: usage may arrive on a chunk that carries choices.
    stream = ScriptedStream(content=["Hi"], usage=FULL_USAGE, usage_with_choices=True)
    with FakeBasetenServer(stream) as server:
        summary = await _probe(server)
    assert summary.usage is not None
    assert summary.usage.output_tokens == 9
    assert summary.usage_source == "provider"


async def test_litellm_fills_in_usage_when_the_provider_sends_none() -> None:
    # Finding L2: with include_usage, LiteLLM 1.111.0 builds a usage block from
    # its local token count when the provider sends none, and nothing in the
    # chunk marks it as an estimate. M01 D13 says an estimate must never be
    # stored as actual usage, so T10 must not trust this blindly.
    with FakeBasetenServer(ScriptedStream(content=["Hi"], usage=None)) as server:
        summary = await _probe(server)
    assert summary.error is None
    assert summary.usage is not None
    assert summary.usage.output_tokens == 1  # "Hi", counted locally
    assert summary.usage.cached_input_tokens is None
    # The probe can tell, from LiteLLM's raw chunk list, that this is not
    # provider usage (CustomStreamWrapper.chunks, an internal attribute).
    assert summary.usage_source == "litellm_estimate"


async def test_reasoning_content_is_separate_from_answer_text() -> None:
    stream = ScriptedStream(reasoning=["Let me ", "think."], content=["Hi"], usage=FULL_USAGE)
    with FakeBasetenServer(stream) as server:
        summary = await _probe(server)
    assert summary.content == "Hi"
    assert summary.reasoning_chars == len("Let me think.")
    assert summary.first_chunk_ms is not None
    assert summary.first_content_ms is not None
    assert summary.first_chunk_ms <= summary.first_content_ms


async def test_reasoning_that_uses_the_whole_budget_leaves_no_answer() -> None:
    stream = ScriptedStream(reasoning=["thinking..."], content=[], finish_reason="length")
    with FakeBasetenServer(stream) as server:
        summary = await _probe(server)
    assert summary.content == ""
    assert summary.finish_reason == "length"
    assert summary.reasoning_chars > 0


async def test_slow_first_chunk_is_measured() -> None:
    stream = ScriptedStream(content=["Hi"], first_chunk_delay_s=0.2)
    with FakeBasetenServer(stream) as server:
        summary = await _probe(server)
    assert summary.first_chunk_ms is not None
    assert summary.first_chunk_ms >= 200


async def test_request_shape_for_a_model_api_call() -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hi"])) as server:
        await _probe(server)
    request = server.requests[-1]
    assert request.path == "/v1/chat/completions"
    assert request.authorization == f"Bearer {KEY}"
    body = request.body
    assert body["model"] == "deepseek-ai/DeepSeek-V4.1-Flash-1017"  # prefix stripped
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["max_tokens"] == 1024
    assert "parallel_tool_calls" not in body
    assert "reasoning_effort" not in body
    # The retry workaround is client-side only; nothing extra goes on the wire.
    assert "max_retries" not in body
    assert "allowed_openai_params" not in body


async def test_response_format_json_schema_is_forwarded_verbatim() -> None:
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "decision",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"action": {"type": "string"}},
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    }
    with FakeBasetenServer(ScriptedStream(content=['{"action":', '"ask"}'])) as server:
        summary = await _probe(server, response_format=response_format)
    assert server.requests[-1].body["response_format"] == response_format
    assert json.loads(summary.content) == {"action": "ask"}


async def test_tool_call_deltas_are_assembled() -> None:
    stream = ScriptedStream(
        tool_call={"name": "get_weather", "arguments": ['{"city":', '"Paris"}']},
        finish_reason="tool_calls",
    )
    with FakeBasetenServer(stream) as server:
        summary = await _probe(server, tools=[WEATHER_TOOL], tool_choice="auto")
    body = server.requests[-1].body
    assert body["tools"] == [WEATHER_TOOL]
    assert body["tool_choice"] == "auto"
    assert summary.finish_reason == "tool_calls"
    assert summary.tool_calls == [("get_weather", '{"city":"Paris"}')]


async def test_parallel_tool_calls_is_rejected_by_litellm_for_baseten() -> None:
    # Not in BasetenConfig.get_supported_openai_params (1.111.0). The request
    # never leaves the process.
    with (
        FakeBasetenServer(ScriptedStream(content=["Hi"])) as server,
        pytest.raises(litellm.UnsupportedParamsError),
    ):
        await probe_stream(
            model=MODEL,
            messages=MESSAGES,
            api_key=KEY,
            api_base=server.base_url,
            max_tokens=1024,
            extra={"tools": [WEATHER_TOOL], "parallel_tool_calls": False},
            raise_client_errors=True,
        )
    assert server.requests == []


async def test_parallel_tool_calls_is_forwarded_when_explicitly_allowed() -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hi"])) as server:
        summary = await _probe(
            server,
            tools=[WEATHER_TOOL],
            parallel_tool_calls=False,
            allowed_openai_params=["parallel_tool_calls"],
        )
    assert summary.error is None
    assert server.requests[-1].body["parallel_tool_calls"] is False


async def test_reasoning_effort_is_forwarded_verbatim() -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hi"])) as server:
        await _probe(server, reasoning_effort="none")
    assert server.requests[-1].body["reasoning_effort"] == "none"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "AuthenticationError(401)"),
        (404, "NotFoundError(404)"),
        (429, "RateLimitError(429)"),
        (500, "InternalServerError(500)"),
        (503, "ServiceUnavailableError(503)"),
    ],
)
async def test_provider_errors_are_summarised_without_provider_text(
    status: int, expected: str
) -> None:
    private_text = "provider-said-something-private"
    with FakeBasetenServer(ScriptedStream(status=status, error_message=private_text)) as server:
        summary = await _probe(server)
    assert summary.error == expected
    assert private_text not in repr(summary)
    assert summary.usage is None
    assert len(server.requests) == 1  # probe_stream keeps max_retries=0 effective


async def _raw_litellm_attempts(server: FakeBasetenServer, **extra: object) -> int:
    with pytest.raises(litellm.InternalServerError):
        stream = await litellm.acompletion(
            model=MODEL,
            messages=MESSAGES,
            api_key=KEY,
            api_base=server.base_url,
            stream=True,
            num_retries=0,
            max_retries=0,
            **extra,
        )
        async for _ in stream:
            pass
    return len(server.requests)


async def test_max_retries_zero_is_dropped_for_baseten_so_the_sdk_retries_twice() -> None:
    # Finding L1: BasetenConfig.map_openai_params copies only its supported
    # params, and "max_retries" is not among them. The OpenAI SDK client then
    # gets its default of 2 retries: 3 HTTP attempts despite max_retries=0.
    with FakeBasetenServer(ScriptedStream(status=500)) as server:
        assert await _raw_litellm_attempts(server) == 3


async def test_allowing_max_retries_restores_a_single_attempt() -> None:
    with FakeBasetenServer(ScriptedStream(status=500)) as server:
        assert await _raw_litellm_attempts(server, allowed_openai_params=["max_retries"]) == 1


async def test_openai_provider_honours_max_retries_zero_for_contrast() -> None:
    with (
        FakeBasetenServer(ScriptedStream(status=500)) as server,
        pytest.raises(litellm.InternalServerError),
    ):
        await litellm.acompletion(
            model="openai/gpt-5.4-mini",
            messages=MESSAGES,
            api_key=KEY,
            api_base=server.base_url,
            num_retries=0,
            max_retries=0,
        )
    assert len(server.requests) == 1


async def test_empty_key_makes_litellm_send_openai_api_key_to_baseten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Finding L3: for baseten/, an empty api_key falls back to OPENAI_API_KEY
    # (main._complete_custom_openai). A wrong-provider key would leave the
    # machine. The value here is synthetic.
    openai_key = "sk-synthetic-openai-key-not-real-0000"
    monkeypatch.setenv("OPENAI_API_KEY", openai_key)
    with FakeBasetenServer(ScriptedStream(content=["Hi"])) as server:
        stream = await litellm.acompletion(
            model=MODEL, messages=MESSAGES, api_key="", api_base=server.base_url, stream=True
        )
        async for _ in stream:
            pass
    assert server.requests[-1].authorization == f"Bearer {openai_key}"


@pytest.mark.parametrize("bad_key", ["", "   "])
async def test_probe_refuses_an_empty_key_before_any_request(bad_key: str) -> None:
    with (
        FakeBasetenServer(ScriptedStream(content=["Hi"])) as server,
        pytest.raises(ValueError, match="api_key"),
    ):
        await probe_stream(
            model=MODEL,
            messages=MESSAGES,
            api_key=bad_key,
            api_base=server.base_url,
            max_tokens=1024,
        )
    assert server.requests == []


async def test_the_key_never_appears_in_the_summary() -> None:
    with FakeBasetenServer(ScriptedStream(status=401, error_message=KEY)) as server:
        summary = await _probe(server)
    assert KEY not in repr(summary)
