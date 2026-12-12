"""The Baseten adapter (REA-76, M01 D9, D10, D11, D19; REA-39 findings L1-L5).

Shared behaviour (keys, usage, retries off, timeouts, error mapping, D19) is
tested for both providers in ``test_llm_litellm.py``. This module covers what
only Baseten has:

* the Model API base URL and the ``baseten/<model>`` LiteLLM string;
* L1: ``allowed_openai_params=["max_retries"]``, without which LiteLLM drops
  ``max_retries=0`` and the OpenAI SDK retries twice;
* ``reasoning_effort="none"`` for ``baseline_response`` (D11 amendment,
  approved 2026-11-30);
* L5: reasoning-only chunks keep the stream alive but are never answer text;
* capability and context checks against LiteLLM's local map, offline.
"""

from typing import Any

import pytest

from app.config import DEFAULT_BASETEN_MODEL, Settings
from app.llm.adapters import litellm_common
from app.llm.adapters.baseten import BASETEN_API_BASE, BasetenAdapter
from app.llm.adapters.openai import OpenAIAdapter
from app.llm.contracts import (
    AttemptRecord,
    ChatMessage,
    LlmRequest,
    LlmStreamEvent,
    ModelConfig,
    PromptRef,
    StreamEnd,
    TextDelta,
)
from app.llm.errors import LlmError, ProviderMismatchError
from app.llm.gateway import LlmGateway, Timeouts, create_gateway, model_capabilities
from tests.conftest import SENTINEL_DATABASE_URL
from tests.fake_openai import (
    FakeOpenAI,
    Reply,
    error_reply,
    finish_chunk,
    text_chunk,
    usage_chunk,
)
from tests.outbound_guard import OutboundGuard
from tests.unit.test_llm_litellm import (
    FAKE_KEY,
    FakeLiteLLMStream,
    _chunk,
    _collect,
    _install,
    _request,
)

MODEL = DEFAULT_BASETEN_MODEL
PROMPT = PromptRef(prompt_id="baseline/interviewer", prompt_version="1", prompt_sha256="0" * 64)


def _baseten_request() -> LlmRequest:
    return _request("baseten", MODEL)


def _adapter(key: str | None = FAKE_KEY) -> BasetenAdapter:
    return BasetenAdapter(key_provider=lambda: key)


def _settings(**overrides: object) -> Settings:
    return Settings(database_url=SENTINEL_DATABASE_URL, **overrides)  # type: ignore[arg-type]


# --- Configuration -----------------------------------------------------------------


def test_the_approved_default_model_and_base_url() -> None:
    # Approved by the developer on 2026-11-30 (REA-76), from the REA-39 recommendation.
    assert DEFAULT_BASETEN_MODEL == "deepseek-ai/DeepSeek-V4.1-Flash-1017"
    assert BASETEN_API_BASE == "https://inference.baseten.co/v1"
    assert _settings().baseten_model == DEFAULT_BASETEN_MODEL


def test_a_blank_model_setting_means_the_default() -> None:
    # Compose passes the empty .env.example placeholder on as "".
    assert _settings(baseten_model="").baseten_model == DEFAULT_BASETEN_MODEL
    assert _settings(baseten_model="   ").baseten_model == DEFAULT_BASETEN_MODEL
    assert _settings(baseten_model="org/other").baseten_model == "org/other"
    # Not configured is still possible in code; session creation then answers 409.
    assert _settings(baseten_model=None).model_for("baseten") is None


# --- What LiteLLM receives ------------------------------------------------------------


async def test_litellm_receives_the_baseten_call(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, FakeLiteLLMStream([_chunk("hi", finish="stop")]))
    await _collect(_adapter().stream(_baseten_request()))
    (call,) = fake.calls
    assert call["model"] == f"baseten/{MODEL}"
    assert call["api_base"] == BASETEN_API_BASE
    assert call["api_key"] == FAKE_KEY
    assert (call["num_retries"], call["max_retries"]) == (0, 0)
    # REA-39 L1: without this LiteLLM drops max_retries for baseten/.
    assert call["allowed_openai_params"] == ["max_retries"]
    assert call["reasoning_effort"] == "none"
    assert call["stream"] is True
    assert call["stream_options"] == {"include_usage": True}
    assert call["max_tokens"] == 64


async def test_openai_calls_stay_without_baseten_options(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, FakeLiteLLMStream([_chunk("hi", finish="stop")]))
    await _collect(OpenAIAdapter(key_provider=lambda: FAKE_KEY).stream(_request()))
    (call,) = fake.calls
    assert "reasoning_effort" not in call  # D11 is unchanged for OpenAI
    assert "allowed_openai_params" not in call


async def test_the_key_is_read_on_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = iter([FAKE_KEY, FAKE_KEY + "-rotated"])
    fake = _install(monkeypatch, FakeLiteLLMStream([_chunk("hi", finish="stop")]))
    adapter = BasetenAdapter(key_provider=lambda: next(keys))
    await _collect(adapter.stream(_baseten_request()))
    await _collect(adapter.stream(_baseten_request()))
    assert [call["api_key"] for call in fake.calls] == [FAKE_KEY, FAKE_KEY + "-rotated"]


# --- On the wire (loopback, real LiteLLM and OpenAI SDK) -------------------------------


async def _loopback(server: FakeOpenAI) -> None:
    request = _baseten_request()
    await _collect(
        litellm_common.stream_completion(
            model=f"baseten/{MODEL}",
            request=request,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            options=_adapter().call_options(request),
        )
    )


async def test_the_wire_request_has_the_model_and_reasoning_effort_only() -> None:
    with FakeOpenAI(Reply(chunks=(text_chunk("hi"), finish_chunk()))) as server:
        await _loopback(server)
    (body,) = server.requests
    assert body["model"] == MODEL  # LiteLLM strips the baseten/ prefix
    assert body["reasoning_effort"] == "none"
    assert body["stream_options"] == {"include_usage": True}
    # The L1 workaround changes the client, not the request body.
    assert "allowed_openai_params" not in body
    assert "max_retries" not in body


async def test_without_the_l1_workaround_litellm_would_retry_three_times() -> None:
    """Guards the reason for ``allowed_openai_params``: if a LiteLLM upgrade fixes
    L1, this test fails and the workaround can be reviewed."""
    request = _baseten_request()
    replies = [error_reply(503, "overloaded")] * 3
    with FakeOpenAI(*replies) as server, pytest.raises(LlmError):
        await _collect(
            litellm_common.stream_completion(
                model=f"baseten/{MODEL}",
                request=request,
                api_key=FAKE_KEY,
                api_base=server.api_base,
                options={"reasoning_effort": "none"},  # no allowed_openai_params
            )
        )
    assert len(server.requests) == 3


async def _loopback_output(
    capfd: pytest.CaptureFixture[str], options: dict[str, Any]
) -> tuple[list[LlmStreamEvent], str]:
    """One loopback call with ``options``; its events and what reached stdout."""
    capfd.readouterr()  # start from an empty capture
    with FakeOpenAI(Reply(chunks=(text_chunk("hi"), finish_chunk(), usage_chunk(5, 2)))) as server:
        events = await _collect(
            litellm_common.stream_completion(
                model=f"baseten/{MODEL}",
                request=_baseten_request(),
                api_key=FAKE_KEY,
                api_base=server.api_base,
                options=options,
            )
        )
    return events, capfd.readouterr().out


async def test_the_provider_list_banner_comes_from_reasoning_effort_none(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """REA-110: the cause, with LiteLLM's debug prints switched back on.

    For ``reasoning_effort="none"`` LiteLLM 1.111.0 checks whether the model
    refuses that level (``responses_api_bridge_check`` →
    ``OpenAIGPT5Config.refuses_reasoning_effort_level``). That check calls
    ``get_llm_provider`` with the model *after* the ``baseten/`` prefix was
    removed and no provider, so LiteLLM prints the banner, raises, catches its own
    error and treats the level as allowed. It happens on every such call.

    If a LiteLLM upgrade stops this, the first assertion fails and
    ``suppress_debug_info`` in ``litellm_common`` can be reviewed. That the
    adapter's calls stay silent with the fix, with usage and the reported model
    unchanged, is ``test_a_loopback_call_writes_nothing_to_stdout``.
    """
    monkeypatch.setattr(litellm_common.litellm, "suppress_debug_info", False)
    options = _adapter().call_options(_baseten_request())
    assert options["reasoning_effort"] == "none"
    events, out = await _loopback_output(capfd, options)
    assert "Provider List: https://docs.litellm.ai/docs/providers" in out
    assert isinstance(events[-1], StreamEnd)  # the call itself succeeds

    without_effort = {k: v for k, v in options.items() if k != "reasoning_effort"}
    _, out = await _loopback_output(capfd, without_effort)
    assert out == ""


# --- Reasoning chunks (L5) ---------------------------------------------------------------


def _reasoning_chunk(text: str) -> dict[str, Any]:
    return {"model": MODEL, "choices": [{"delta": {"reasoning_content": text}}]}


async def test_reasoning_chunks_are_never_answer_text(monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = [_reasoning_chunk("thinking"), _reasoning_chunk("more"), _chunk("Hi", finish="stop")]
    _install(monkeypatch, FakeLiteLLMStream(chunks))
    events = await _collect(_adapter().stream(_baseten_request()))
    assert [e for e in events if isinstance(e, TextDelta)] == [TextDelta(text="Hi")]


async def test_reasoning_chunks_keep_the_first_chunk_timer_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L5: a reasoning chunk is a provider chunk, so it resets the D10 first-chunk
    timer (REA-34: any chunk counts). Gaps of 50 ms against a 300 ms limit; the
    text arrives after about 650 ms."""
    chunks = [*([_reasoning_chunk("…")] * 12), _chunk("Hi", finish="stop")]
    _install(monkeypatch, FakeLiteLLMStream(chunks, delay=0.05))
    records: list[AttemptRecord] = []

    async def recorder(record: AttemptRecord) -> None:
        records.append(record)

    gateway = LlmGateway(
        "baseten",
        _adapter(),
        model_config=ModelConfig.single(MODEL),
        recorder=recorder,
        timeouts=Timeouts(first_chunk_seconds=0.3, idle_seconds=0.3, total_seconds=10),
    )
    request = gateway.build_request(
        task="baseline_response",
        messages=[ChatMessage(role="user", content="hello")],
        prompt_ref=PROMPT,
    )
    events = [e async for e in gateway.stream(request)]
    assert [e for e in events if isinstance(e, TextDelta)] == [TextDelta(text="Hi")]
    assert [r.status for r in records] == ["succeeded"]


async def test_a_reasoning_only_stream_has_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """The budget ran out while reasoning: no ``TextDelta``. The baseline turns this
    into an error, never an empty assistant message (tested in REA-66)."""
    _install(monkeypatch, FakeLiteLLMStream([_reasoning_chunk("…"), _chunk(finish="length")]))
    events = await _collect(_adapter().stream(_baseten_request()))
    assert not any(isinstance(e, TextDelta) for e in events)
    assert isinstance(events[-1], StreamEnd)
    assert events[-1].finish_reason == "length"


# --- Isolation ---------------------------------------------------------------------------


def test_a_baseten_session_cannot_use_the_openai_adapter() -> None:
    with pytest.raises(ProviderMismatchError):
        LlmGateway(
            "baseten",
            OpenAIAdapter(key_provider=lambda: FAKE_KEY),
            model_config=ModelConfig.single(MODEL),
        )


def test_an_openai_session_cannot_use_the_baseten_adapter() -> None:
    with pytest.raises(ProviderMismatchError):
        LlmGateway("openai", _adapter(), model_config=ModelConfig.single("gpt-5.4-mini"))


async def test_a_baseten_session_cannot_use_an_openai_request_or_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _install(monkeypatch, FakeLiteLLMStream([_chunk("hi", finish="stop")]))
    gateway = LlmGateway("baseten", _adapter(), model_config=ModelConfig.single(MODEL))
    with pytest.raises(ProviderMismatchError):
        await _collect(gateway.stream(_request("openai", "gpt-5.4-mini")))
    with pytest.raises(LlmError) as raised:
        await _collect(gateway.stream(_request("baseten", "gpt-5.4-mini")))
    assert (raised.value.code, raised.value.retryable) == ("internal_error", False)
    assert fake.calls == []


# --- Gateway factory and capability -------------------------------------------------------


def test_litellm_mode_builds_the_baseten_adapter() -> None:
    gateway = create_gateway(
        settings=_settings(),
        provider="baseten",
        model_config=ModelConfig.single(MODEL),
        key_provider=lambda: None,
    )
    assert (gateway.session_provider, gateway.adapter_name) == ("baseten", "litellm")


def test_fake_mode_serves_baseten_with_the_fake_adapter() -> None:
    gateway = create_gateway(
        settings=_settings(llm_adapter="fake"),
        provider="baseten",
        model_config=ModelConfig.single(MODEL),
        key_provider=lambda: None,
    )
    assert (gateway.session_provider, gateway.adapter_name) == ("baseten", "fake")


def test_capabilities_of_the_default_model_are_read_offline(no_outbound: OutboundGuard) -> None:
    """M07 A1 (was ``verified`` / ``unverified``): records first, then the local map."""
    default = model_capabilities(_settings(), "baseten", MODEL)
    assert default is not None
    assert default.structured_output == "unverified"  # the REA-16 record
    assert default.parallel_tool_calls == "unknown"  # no source says it
    unknown = model_capabilities(_settings(), "baseten", "org/not-in-the-map")
    assert unknown is not None
    assert set(unknown.statuses().values()) == {"unknown"}
    assert model_capabilities(_settings(llm_adapter="fake"), "baseten", MODEL) is None


def test_fits_context_with_the_real_token_counter_runs_offline(no_outbound: OutboundGuard) -> None:
    """The default model is in LiteLLM's map with a 1M window. Counting must not
    download a tokenizer (the guard would fail the test)."""
    assert _adapter().fits_context(_baseten_request()) is True
