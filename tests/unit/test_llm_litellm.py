"""The LiteLLM streaming loop and its two adapters, OpenAI and Baseten (M01 D9,
D10, D13, D19; Baseten REA-76).

Tests that touch an adapter, the wire or the gateway run for both providers
(``provider`` fixture), as M01-T10 asks: retries, timeouts, ``stream_interrupted``
and the error mapping must behave the same. Baseten-only behaviour (the L1
retries workaround, ``reasoning_effort``) is in ``test_llm_baseten.py``.

Two kinds of tests:

* with ``litellm.acompletion`` replaced, to check the arguments, the chunk
  handling and the exception mapping exactly;
* against ``tests/fake_openai.py`` on loopback, through the real LiteLLM and
  OpenAI SDK code, to count HTTP attempts and see the wire behaviour.

No test reaches a real provider. The D19 test resolves ``api.openai.com`` to a
documentation address (TEST-NET-3), and the ``no_outbound`` guard blocks it.
"""

import asyncio
import socket
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import structlog

from app.config import DEFAULT_BASETEN_MODEL
from app.llm.adapters import litellm_common
from app.llm.adapters.baseten import BASETEN_API_BASE, BasetenAdapter
from app.llm.adapters.litellm_common import (
    complete_structured,
    map_exception,
    stream_completion,
)
from app.llm.adapters.openai import OPENAI_API_BASE, OpenAIAdapter
from app.llm.contracts import (
    AttemptRecord,
    ChatMessage,
    LlmRequest,
    LlmStreamEvent,
    ModelConfig,
    PromptRef,
    ProviderChunk,
    StreamEnd,
    StructuredOutput,
    StructuredResult,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import LlmError, ProviderMismatchError
from app.llm.gateway import LlmGateway, Timeouts
from tests.fake_openai import (
    FakeOpenAI,
    Reply,
    completion_body,
    error_reply,
    finish_chunk,
    output_limit_reply,
    text_chunk,
    usage_chunk,
)
from tests.outbound_guard import OutboundGuard

# Through the adapter module, which configures the offline environment first (D10).
litellm = litellm_common.litellm

FAKE_KEY = "sk-test-not-a-real-key-0000000000"  # synthetic
PROVIDER_MODEL = "gpt-5.4-mini-2026-03-17"


type KeyProvider = Callable[[], str | None]
type Adapter = OpenAIAdapter | BasetenAdapter


@dataclass(frozen=True)
class ProviderCase:
    """What differs between the two LiteLLM adapters, for parameterized tests."""

    name: str
    model: str
    litellm_model: str
    api_base: str
    host: str
    make: Callable[[KeyProvider], Adapter]

    def adapter(self, key: str | None = FAKE_KEY) -> Adapter:
        return self.make(lambda: key)

    def request(self) -> LlmRequest:
        return _request(self.name, self.model)


OPENAI = ProviderCase(
    "openai",
    "gpt-5.4-mini",
    "openai/gpt-5.4-mini",
    OPENAI_API_BASE,
    "api.openai.com",
    lambda key_provider: OpenAIAdapter(key_provider=key_provider),
)
BASETEN = ProviderCase(
    "baseten",
    DEFAULT_BASETEN_MODEL,
    f"baseten/{DEFAULT_BASETEN_MODEL}",
    BASETEN_API_BASE,
    "inference.baseten.co",
    lambda key_provider: BasetenAdapter(key_provider=key_provider),
)


@pytest.fixture(params=[OPENAI, BASETEN], ids=lambda case: case.name)
def provider(request: pytest.FixtureRequest) -> ProviderCase:
    case: ProviderCase = request.param
    return case


def _request(provider: str = "openai", model: str = "gpt-5.4-mini") -> LlmRequest:
    return LlmRequest(
        provider=provider,
        model=model,
        messages=[ChatMessage(role="user", content="hello")],
        task="baseline_response",
        profile="balanced",
        max_output_tokens=64,
        prompt_ref=PromptRef(
            prompt_id="baseline/interviewer", prompt_version="1", prompt_sha256="0" * 64
        ),
    )


async def _collect(events: AsyncIterator[LlmStreamEvent]) -> list[LlmStreamEvent]:
    return [event async for event in events]


# --- With acompletion replaced -------------------------------------------------


class FakeLiteLLMStream:
    """Shaped like LiteLLM's ``CustomStreamWrapper``: iterable, ``chunks``, ``aclose``.

    Like LiteLLM, it appends each provider chunk to ``chunks`` as it arrives,
    before returning it. ``provider_chunks`` replaces that list (for chunks the
    provider never sent). ``delay`` waits before each chunk; ``hang_after``
    keeps the stream open after the last chunk.
    """

    def __init__(
        self,
        chunks: list[Any],
        *,
        provider_chunks: list[Any] | None = None,
        delay: float = 0.0,
        hang_after: bool = False,
    ) -> None:
        self._chunks = chunks
        self._fixed = provider_chunks is not None
        self.chunks: list[Any] = provider_chunks if provider_chunks is not None else []
        self._provider_response_model = PROVIDER_MODEL
        self._delay = delay
        self._hang_after = hang_after
        self.closed = False

    def __aiter__(self) -> AsyncIterator[Any]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[Any]:
        for chunk in self._chunks:
            if self._delay:
                await asyncio.sleep(self._delay)
            if isinstance(chunk, Exception):
                raise chunk
            if not self._fixed and hasattr(self, "chunks"):
                self.chunks.append(chunk)
            yield chunk
        if self._hang_after:
            await asyncio.sleep(3600)

    async def aclose(self) -> None:
        self.closed = True


class Acompletion:
    def __init__(self, result: FakeLiteLLMStream | Exception) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> FakeLiteLLMStream:
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _install(monkeypatch: pytest.MonkeyPatch, result: FakeLiteLLMStream | Exception) -> Acompletion:
    fake = Acompletion(result)
    monkeypatch.setattr(litellm_common.litellm, "acompletion", fake)
    return fake


def _chunk(text: str | None = None, *, finish: str | None = None, usage: Any = None) -> Any:
    choices = (
        []
        if text is None and finish is None
        else [{"delta": {"content": text}, "finish_reason": finish}]
    )
    return {"model": "gpt-5.4-mini", "choices": choices, "usage": usage}


USAGE = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}


async def test_litellm_receives_retries_off_an_explicit_key_and_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _install(monkeypatch, FakeLiteLLMStream([_chunk("hi", finish="stop")]))
    adapter = OpenAIAdapter(key_provider=lambda: FAKE_KEY)
    await _collect(adapter.stream(_request()))
    (call,) = fake.calls
    assert call["num_retries"] == 0
    assert call["max_retries"] == 0
    assert call["api_key"] == FAKE_KEY
    assert call["api_base"] == OPENAI_API_BASE == "https://api.openai.com/v1"
    assert call["model"] == "openai/gpt-5.4-mini"
    assert call["stream"] is True
    assert call["stream_options"] == {"include_usage": True}
    assert call["max_tokens"] == 64
    assert call["messages"] == [{"role": "user", "content": "hello"}]
    assert "reasoning_effort" not in call


@pytest.mark.parametrize("key", [None, "", "   ", "\t\n"])
async def test_a_missing_or_blank_key_fails_before_any_call(
    monkeypatch: pytest.MonkeyPatch, key: str | None, provider: ProviderCase
) -> None:
    # REA-39 L3: for baseten/ an empty key falls back to OPENAI_API_KEY.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-key-must-never-be-used-000000")
    monkeypatch.setenv("BASETEN_API_KEY", "env-key-must-never-be-used-000000")
    fake = _install(monkeypatch, FakeLiteLLMStream([]))
    with pytest.raises(LlmError) as raised:
        await _collect(provider.adapter(key).stream(provider.request()))
    assert raised.value.code == "provider_key_missing"
    assert raised.value.before_call is True  # REA-113: the gateway records no attempt
    assert fake.calls == []


async def test_the_common_loop_refuses_a_blank_key_too(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, FakeLiteLLMStream([]))
    with pytest.raises(LlmError, match="no API key") as raised:
        await _collect(
            stream_completion(model="openai/x", request=_request(), api_key=" ", api_base="x")
        )
    assert raised.value.before_call is True
    assert fake.calls == []


async def test_the_adapter_refuses_another_provider(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    other = BASETEN if provider is OPENAI else OPENAI
    fake = _install(monkeypatch, FakeLiteLLMStream([]))
    with pytest.raises(ProviderMismatchError) as raised:
        await _collect(provider.adapter().stream(other.request()))
    assert raised.value.before_call is True
    assert fake.calls == []


async def test_usage_on_a_final_empty_chunk_gives_one_usage_report(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    chunks = [_chunk("Hel"), _chunk("lo", finish="stop"), _chunk(usage=USAGE)]
    _install(monkeypatch, FakeLiteLLMStream(chunks))
    events = await _collect(provider.adapter().stream(provider.request()))
    assert events == [
        TextDelta(text="Hel"),
        TextDelta(text="lo"),
        UsageReport(usage=Usage(input_tokens=7, output_tokens=2, total_tokens=9)),
        StreamEnd(finish_reason="stop", model_reported=PROVIDER_MODEL),
    ]


async def test_usage_on_a_chunk_that_still_has_text_gives_one_usage_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LiteLLM issue #28735: a usage chunk can still carry ``choices``.

    Usage comes before that chunk's text, so it is recorded even if the caller
    stops reading at the text.
    """
    chunks = [_chunk("Hel"), _chunk("lo", finish="stop", usage=USAGE)]
    _install(monkeypatch, FakeLiteLLMStream(chunks))
    events = await _collect(OpenAIAdapter(key_provider=lambda: FAKE_KEY).stream(_request()))
    assert [type(e).__name__ for e in events] == [
        "TextDelta",
        "UsageReport",
        "TextDelta",
        "StreamEnd",
    ]
    assert events[2] == TextDelta(text="lo")


async def test_usage_that_litellm_invented_is_not_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """D13: the provider's own chunks had no usage, so the block is LiteLLM's estimate."""
    provider_chunks = [_chunk("hi", finish="stop")]
    _install(
        monkeypatch,
        FakeLiteLLMStream([*provider_chunks, _chunk(usage=USAGE)], provider_chunks=provider_chunks),
    )
    events = await _collect(OpenAIAdapter(key_provider=lambda: FAKE_KEY).stream(_request()))
    assert not any(isinstance(e, UsageReport) for e in events)


async def test_usage_is_not_reported_when_the_source_cannot_be_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeLiteLLMStream([_chunk("hi", finish="stop", usage=USAGE)])
    del stream.chunks  # a LiteLLM release without the internal attribute
    del stream._provider_response_model
    _install(monkeypatch, stream)
    events = await _collect(OpenAIAdapter(key_provider=lambda: FAKE_KEY).stream(_request()))
    assert not any(isinstance(e, UsageReport) for e in events)
    assert events[-1] == StreamEnd(finish_reason="stop", model_reported=None)


@pytest.mark.parametrize(
    ("finish", "expected"),
    [("stop", "stop"), ("length", "length"), ("tool_calls", "other"), (None, "other")],
)
async def test_finish_reasons(
    monkeypatch: pytest.MonkeyPatch, finish: str | None, expected: str
) -> None:
    _install(monkeypatch, FakeLiteLLMStream([_chunk("x", finish=finish)]))
    events = await _collect(OpenAIAdapter(key_provider=lambda: FAKE_KEY).stream(_request()))
    assert events[-1] == StreamEnd(finish_reason=expected, model_reported=PROVIDER_MODEL)  # type: ignore[arg-type]


async def test_the_stream_is_closed_after_success_failure_and_early_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = OpenAIAdapter(key_provider=lambda: FAKE_KEY)

    done = FakeLiteLLMStream([_chunk("a", finish="stop")])
    _install(monkeypatch, done)
    await _collect(adapter.stream(_request()))

    failed = FakeLiteLLMStream([_chunk("a"), litellm.APIConnectionError("boom", "openai", "m")])
    _install(monkeypatch, failed)
    with pytest.raises(LlmError):
        await _collect(adapter.stream(_request()))

    stopped = FakeLiteLLMStream([_chunk("a"), _chunk("b"), _chunk("c")])
    _install(monkeypatch, stopped)
    events = adapter.stream(_request())
    await anext(events)
    await events.aclose()

    assert (done.closed, failed.closed, stopped.closed) == (True, True, True)


def _response(status: int, headers: dict[str, str] | None = None) -> httpx.Response:
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return httpx.Response(status, headers=headers or {}, request=request)


SECRET = "SECRET-PROMPT-ECHO"  # noqa: S105  # a marker, not a credential


def _exceptions() -> Iterator[tuple[Exception, str, bool]]:
    """(LiteLLM exception, expected D10 code, transient)."""
    m, p = "gpt-5.4-mini", "openai"
    yield litellm.ContextWindowExceededError(SECRET, m, p), "context_too_large", False
    yield litellm.ContentPolicyViolationError(SECRET, m, p), "content_policy", False
    yield litellm.AuthenticationError(SECRET, p, m), "provider_auth_failed", False
    yield (
        litellm.PermissionDeniedError(SECRET, p, m, _response(403)),
        "provider_permission_denied",
        False,
    )
    yield litellm.NotFoundError(SECRET, m, p), "model_not_found", False
    yield litellm.RateLimitError(SECRET, p, m), "provider_rate_limited", True
    yield (
        litellm.RateLimitError(f"{SECRET} insufficient_quota", p, m),
        "provider_quota_exhausted",
        False,
    )
    yield litellm.Timeout(SECRET, m, p), "provider_timeout", True
    yield litellm.APIConnectionError(SECRET, p, m), "provider_unavailable", True
    yield litellm.InternalServerError(SECRET, p, m), "provider_unavailable", True
    yield litellm.ServiceUnavailableError(SECRET, p, m), "provider_unavailable", True
    yield litellm.BadRequestError(SECRET, m, p), "provider_bad_request", False
    yield litellm.UnsupportedParamsError(SECRET, p, m), "provider_bad_request", False
    yield KeyError(SECRET), "internal_error", False


@pytest.mark.parametrize(
    ("exc", "code", "transient"),
    list(_exceptions()),
    ids=lambda v: getattr(v, "__name__", None) or (v if isinstance(v, str) else type(v).__name__),
)
def test_exception_mapping(exc: Exception, code: str, transient: bool) -> None:
    error = map_exception(exc)
    assert (error.code, error.transient) == (code, transient)
    assert SECRET not in str(error), "provider error text must never be copied"


def test_rate_limit_retry_after_is_read_from_the_response() -> None:
    exc = litellm.RateLimitError(
        "slow", "openai", "m", response=_response(429, {"retry-after": "3"})
    )
    assert map_exception(exc).retry_after == 3.0
    exc = litellm.RateLimitError(
        "slow", "openai", "m", response=_response(429, {"retry-after-ms": "1500"})
    )
    assert map_exception(exc).retry_after == 1.5


def _retry_after_header(value: str, now: datetime) -> float | None:
    response = _response(429, {"retry-after": value})
    exc = litellm.RateLimitError("slow", "openai", "m", response=response)
    return map_exception(exc, now=now).retry_after


def test_an_http_date_retry_after_becomes_the_seconds_left() -> None:
    now = datetime(2026, 10, 21, 7, 27, 53, tzinfo=UTC)
    assert _retry_after_header("Wed, 21 Oct 2026 07:28:00 GMT", now) == 7.0
    # The gateway caps the wait at 20 s; the adapter reports what was asked for.
    assert _retry_after_header("Wed, 21 Oct 2026 07:29:00 GMT", now) == 67.0


def test_an_http_date_in_the_past_means_no_wait_and_garbage_is_ignored() -> None:
    now = datetime(2026, 10, 21, 7, 30, tzinfo=UTC)
    assert _retry_after_header("Wed, 21 Oct 2026 07:28:00 GMT", now) == 0.0
    assert _retry_after_header("soon", now) is None


def test_capabilities_of_a_known_and_an_unknown_model() -> None:
    """M07 A1 (was: ``verified`` when the map knows the model, M01 D11)."""
    adapter = OpenAIAdapter(key_provider=lambda: None)
    known = adapter.model_capabilities("gpt-5.4-mini")
    assert known.cost_known == "unverified"  # the map prices it
    unknown = adapter.model_capabilities("not-a-real-model-name")
    assert set(unknown.statuses().values()) == {"unknown"}


def test_a_model_the_map_says_cannot_stream_is_unknown_with_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M07 A1 changes M01 D11: no longer refused; the map is not authoritative."""
    monkeypatch.setattr(
        litellm_common.litellm, "get_model_info", lambda model: {"supports_native_streaming": False}
    )
    capabilities = litellm_common.model_capabilities("openai", "x", "openai/x")
    assert capabilities.streaming == "unknown"
    assert len(capabilities.warnings) == 1


def _with_window(monkeypatch: pytest.MonkeyPatch, info: dict[str, Any] | Exception) -> None:
    def fake_info(model: str) -> dict[str, Any]:
        if isinstance(info, Exception):
            raise info
        return info

    monkeypatch.setattr(litellm_common.litellm, "get_model_info", fake_info)
    monkeypatch.setattr(litellm_common.litellm, "token_counter", lambda **kwargs: 1000)


def test_fits_context_counts_the_input_plus_the_output_reserve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _request()  # max_output_tokens=64; the stubbed count is 1000
    _with_window(monkeypatch, {"max_input_tokens": 1064})
    assert litellm_common.fits_context("openai/x", request) is True
    _with_window(monkeypatch, {"max_input_tokens": 1063})
    assert litellm_common.fits_context("openai/x", request) is False


def test_fits_context_is_unknown_without_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_window(monkeypatch, {"max_input_tokens": None})
    assert litellm_common.fits_context("openai/x", _request()) is None
    _with_window(monkeypatch, Exception("not in the map"))
    assert litellm_common.fits_context("openai/x", _request()) is None


def test_a_token_count_failure_with_a_known_window_is_a_controlled_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A broken tokenizer or cache must not silently skip the check (REA-66 review).
    _with_window(monkeypatch, {"max_input_tokens": 100_000})

    def broken(**kwargs: object) -> int:
        raise RuntimeError("tokenizer file missing: <request text>")

    monkeypatch.setattr(litellm_common.litellm, "token_counter", broken)
    with pytest.raises(LlmError) as caught:
        litellm_common.fits_context("openai/x", _request())
    assert caught.value.code == "internal_error"
    assert "request text" not in str(caught.value)


def test_fits_context_with_the_real_token_counter_runs_offline(no_outbound: OutboundGuard) -> None:
    # The real tokenizer (REA-109 verified cache) and the real model map; no network.
    adapter = OpenAIAdapter(key_provider=lambda: None)
    assert adapter.fits_context(_request()) is True


# --- Through the real LiteLLM, against a loopback fake --------------------------


async def _loopback(server: FakeOpenAI, case: ProviderCase = OPENAI) -> list[LlmStreamEvent]:
    """The adapter's own LiteLLM call, model and options, sent to the loopback server."""
    request = case.request()
    return await _collect(
        stream_completion(
            model=case.litellm_model,
            request=request,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            options=case.adapter().call_options(request),
        )
    )


async def test_loopback_stream_with_provider_usage(provider: ProviderCase) -> None:
    reply = Reply(chunks=(text_chunk("Hel"), text_chunk("lo"), finish_chunk(), usage_chunk(5, 2)))
    with FakeOpenAI(reply) as server:
        events = await _loopback(server, provider)
    assert [e for e in events if isinstance(e, TextDelta)] == [
        TextDelta(text="Hel"),
        TextDelta(text="lo"),
    ]
    # Exactly what the provider sent: LiteLLM's reasoning_tokens=0 is not taken over.
    assert UsageReport(usage=Usage(input_tokens=5, output_tokens=2, total_tokens=7)) in events
    assert events[-1] == StreamEnd(finish_reason="stop", model_reported=PROVIDER_MODEL)
    assert server.requests[0]["stream_options"] == {"include_usage": True}


async def test_loopback_stream_without_provider_usage_reports_none(
    provider: ProviderCase,
) -> None:
    """D13, and REA-109 end to end: LiteLLM counts tokens locally here (tiktoken).

    On Windows the bundled tokenizer files are CRLF in the wheel; without the
    verified cache tiktoken would try to download them and the guard would fail
    this test.
    """
    with FakeOpenAI(Reply(chunks=(text_chunk("Hello"), finish_chunk()))) as server:
        events = await _loopback(server, provider)
    assert not any(isinstance(e, UsageReport) for e in events)
    assert events[0] == TextDelta(text="Hello")


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (error_reply(500, "server_error"), "provider_unavailable"),
        (error_reply(503, "overloaded"), "provider_unavailable"),
        (error_reply(429, "rate_limit_exceeded"), "provider_rate_limited"),
        (error_reply(429, "insufficient_quota"), "provider_quota_exhausted"),
        (error_reply(401, "invalid_api_key"), "provider_auth_failed"),
        (error_reply(404, "model_not_found"), "model_not_found"),
    ],
)
async def test_loopback_errors_make_exactly_one_http_attempt(
    reply: Reply, code: str, provider: ProviderCase
) -> None:
    """Retries are off in LiteLLM and in the OpenAI SDK: one request, then the mapped error.

    D19 by counting requests, not by reading kwargs: for ``baseten/`` LiteLLM drops
    ``max_retries=0`` unless it is allowed explicitly (REA-39 L1), and the SDK
    would then send 3 requests.
    """
    with (
        FakeOpenAI(reply, Reply(chunks=(text_chunk("never"),)), Reply(chunks=())) as server,
        pytest.raises(LlmError) as raised,
    ):
        await _loopback(server, provider)
    assert len(server.requests) == 1
    assert raised.value.code == code


async def test_loopback_retry_after_header_reaches_the_error(provider: ProviderCase) -> None:
    reply = error_reply(429, "rate_limit_exceeded", {"retry-after": "2"})
    with FakeOpenAI(reply) as server, pytest.raises(LlmError) as raised:
        await _loopback(server, provider)
    assert raised.value.retry_after == 2.0


async def test_a_fake_key_call_goes_only_to_the_provider_host_443(
    monkeypatch: pytest.MonkeyPatch, no_outbound: OutboundGuard, provider: ProviderCase
) -> None:
    """D19: the only destination is the provider's own host, and the guard blocks it.

    Stray base-URL variables must not redirect the call (REA-39 L3).
    """
    monkeypatch.setenv("OPENAI_API_BASE", "http://203.0.113.99:8080/v1")
    monkeypatch.setenv("BASETEN_API_BASE", "http://203.0.113.99:8080/v1")
    resolved: list[tuple[str, int]] = []
    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in {"127.0.0.1", "localhost", "::1"}:
            return real_getaddrinfo(host, port, *args, **kwargs)
        resolved.append((host, int(port)))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.10", int(port)))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(LlmError) as raised:
        await _collect(provider.adapter().stream(provider.request()))
    assert raised.value.code == "provider_unavailable"
    assert set(resolved) == {(provider.host, 443)}
    assert no_outbound.blocked and all(
        tuple(a)[:2] == ("203.0.113.10", 443) for a in no_outbound.blocked
    )
    no_outbound.blocked.clear()  # provoked on purpose


def test_litellm_callbacks_stay_empty() -> None:
    """D10: no success/failure callbacks, so no call data leaves through a logger."""
    for name in ("callbacks", "success_callback", "failure_callback", "_async_success_callback"):
        assert getattr(litellm, name) == [], name


def test_litellm_debug_prints_are_off() -> None:
    """REA-110: LiteLLM's ``print()`` banners bypass the JSON logs, so they are off."""
    assert litellm.suppress_debug_info is True


async def test_a_loopback_call_writes_nothing_to_stdout(
    provider: ProviderCase, capfd: pytest.CaptureFixture[str]
) -> None:
    """REA-110: stdout carries only the app's JSON log lines. LiteLLM printed a
    ``Provider List`` banner on every Baseten call (see ``test_llm_baseten.py``).

    Usage and the reported model come out as before (REA-74).
    """
    reply = Reply(chunks=(text_chunk("Hi"), finish_chunk(), usage_chunk(5, 2)))
    with FakeOpenAI(reply) as server:
        events = await _loopback(server, provider)
    assert UsageReport(usage=Usage(input_tokens=5, output_tokens=2, total_tokens=7)) in events
    assert events[-1] == StreamEnd(finish_reason="stop", model_reported=PROVIDER_MODEL)
    assert capfd.readouterr().out == ""


async def test_a_loopback_error_writes_nothing_to_stdout(
    provider: ProviderCase, capfd: pytest.CaptureFixture[str]
) -> None:
    """REA-110: LiteLLM also prints a ``Give Feedback / Get Help`` banner for every
    provider error it maps. The error itself still arrives, mapped."""
    with FakeOpenAI(error_reply(503, "overloaded")) as server, pytest.raises(LlmError) as raised:
        await _loopback(server, provider)
    assert raised.value.code == "provider_unavailable"
    assert capfd.readouterr().out == ""


# --- Through the gateway: timeouts on provider chunks, usage kept on failure ----


def _gateway(
    records: list[AttemptRecord], timeouts: Timeouts, case: ProviderCase = OPENAI
) -> LlmGateway:
    async def recorder(record: AttemptRecord) -> None:
        records.append(record)

    return LlmGateway(
        case.name,
        case.adapter(),
        model_config=ModelConfig.single(case.model),
        recorder=recorder,
        timeouts=timeouts,
    )


def _gateway_request(gateway: LlmGateway) -> LlmRequest:
    return gateway.build_request(
        task="baseline_response",
        messages=[ChatMessage(role="user", content="hello")],
        prompt_ref=PromptRef(
            prompt_id="baseline/interviewer", prompt_version="1", prompt_sha256="0" * 64
        ),
    )


async def test_provider_chunks_without_text_keep_the_first_chunk_timer_fresh(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    """Chunks without text every 50 ms, text after about 650 ms: a 300 ms limit must not fire.

    The margins are wide on purpose: each gap is 6 times shorter than the limit,
    and the text still arrives after twice the limit, so without the fix the test
    fails every time, and with it scheduler jitter cannot make it fail.
    """
    role_only = {"model": "m", "choices": [{"delta": {"role": "assistant"}}]}
    chunks = [*([role_only] * 12), _chunk("hi", finish="stop")]
    _install(monkeypatch, FakeLiteLLMStream(chunks, delay=0.05))
    records: list[AttemptRecord] = []
    gateway = _gateway(
        records, Timeouts(first_chunk_seconds=0.3, idle_seconds=0.3, total_seconds=10), provider
    )
    events = [e async for e in gateway.stream(_gateway_request(gateway))]
    assert [e for e in events if isinstance(e, TextDelta)] == [TextDelta(text="hi")]
    assert not any(isinstance(e, ProviderChunk) for e in events), "never passed on"
    assert [r.status for r in records] == ["succeeded"]


async def test_a_provider_that_goes_silent_still_times_out(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    _install(monkeypatch, FakeLiteLLMStream([_chunk("a")], hang_after=True))
    records: list[AttemptRecord] = []
    gateway = _gateway(
        records, Timeouts(first_chunk_seconds=1, idle_seconds=0.05, total_seconds=5), provider
    )
    with pytest.raises(LlmError) as raised:
        _ = [e async for e in gateway.stream(_gateway_request(gateway))]
    assert raised.value.code == "provider_timeout"


async def test_usage_received_before_a_failure_is_recorded(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    """A failure after text is ``stream_interrupted``, and the usage so far is kept."""
    error = litellm.APIConnectionError("boom", provider.name, "m")
    chunks = [_chunk("a"), _chunk(usage=USAGE), error]
    _install(monkeypatch, FakeLiteLLMStream(chunks))
    records: list[AttemptRecord] = []
    gateway = _gateway(records, Timeouts(), provider)
    with pytest.raises(LlmError, match="interrupted"):
        _ = [e async for e in gateway.stream(_gateway_request(gateway))]
    (record,) = records
    assert record.status == "failed"
    assert record.usage == Usage(input_tokens=7, output_tokens=2, total_tokens=9)


async def test_usage_received_before_a_cancel_is_recorded(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    """Usage rides on the chunk with the last text; the consumer is cancelled at that text."""
    chunks = [_chunk("a"), _chunk("b", usage=USAGE)]
    _install(monkeypatch, FakeLiteLLMStream(chunks, hang_after=True))
    records: list[AttemptRecord] = []
    gateway = _gateway(records, Timeouts(), provider)
    reached_b = asyncio.Event()

    async def consume() -> None:
        # aclosing: a cancelled consumer closes the stream now (see LlmGateway.stream).
        async with aclosing(gateway.stream(_gateway_request(gateway))) as events:
            async for event in events:
                if event == TextDelta(text="b"):
                    reached_b.set()
                    await asyncio.sleep(3600)  # the user presses Stop here

    task = asyncio.create_task(consume())
    await reached_b.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (record,) = records
    assert record.status == "cancelled"
    assert record.usage == Usage(input_tokens=7, output_tokens=2, total_tokens=9)


async def test_the_gateway_retries_a_transient_error_once_per_attempt_on_the_wire(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    """D10 end to end: a 503 before any text is retried by the gateway only. The
    wire sees exactly 2 requests (1 failed + 1 retry), not 3 per attempt from the
    SDK (REA-39 L1 for baseten)."""
    adapter_module = "app.llm.adapters.openai" if provider is OPENAI else "app.llm.adapters.baseten"
    base_name = "OPENAI_API_BASE" if provider is OPENAI else "BASETEN_API_BASE"
    with FakeOpenAI(
        error_reply(503, "overloaded"),
        Reply(chunks=(text_chunk("ok"), finish_chunk())),
        Reply(chunks=(text_chunk("never"), finish_chunk())),
    ) as server:
        monkeypatch.setattr(f"{adapter_module}.{base_name}", server.api_base)
        records: list[AttemptRecord] = []
        gateway = LlmGateway(
            provider.name,
            provider.adapter(),
            model_config=ModelConfig.single(provider.model),
            recorder=_append_to(records),
            sleep=_no_sleep,
        )
        events = [e async for e in gateway.stream(_gateway_request(gateway))]
    assert len(server.requests) == 2
    assert [e for e in events if isinstance(e, TextDelta)] == [TextDelta(text="ok")]
    assert [(r.attempt, r.status) for r in records] == [(1, "failed"), (2, "succeeded")]


def _append_to(records: list[AttemptRecord]) -> Callable[[AttemptRecord], Any]:
    async def recorder(record: AttemptRecord) -> None:
        records.append(record)

    return recorder


async def _no_sleep(seconds: float) -> None:
    return None


# --- Structured calls (M02 D9, REA-19) ------------------------------------------------

STRUCTURED = StructuredOutput(
    name="Answer",
    json_schema={
        "type": "object",
        "properties": {"word": {"type": "string"}},
        "required": ["word"],
        "additionalProperties": False,
    },
)


def _decision_request(provider: ProviderCase) -> LlmRequest:
    return provider.request().model_copy(update={"task": "decision", "profile": "fast"})


class FakeCompletion:
    """Shaped like LiteLLM's non-streamed ``ModelResponse``."""

    def __init__(
        self,
        content: str | None,
        usage: dict[str, Any] | None,
        model: str | None,
        finish_reason: str | None = "stop",
    ):
        self.choices = [{"message": {"content": content}, "finish_reason": finish_reason}]
        self.usage = usage
        self._hidden_params = {"provider_response_model": model}


async def test_a_structured_call_sends_a_strict_schema_and_no_stream(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    fake = _install(monkeypatch, FakeCompletion('{"word": "hi"}', USAGE, PROVIDER_MODEL))  # type: ignore[arg-type]
    request = _decision_request(provider)
    result = await provider.adapter().complete_structured(request, STRUCTURED)
    (call,) = fake.calls
    assert call["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Answer", "schema": STRUCTURED.json_schema, "strict": True},
    }
    assert call["stream"] is False
    assert "stream_options" not in call
    assert (call["num_retries"], call["max_retries"]) == (0, 0)
    assert (call["api_key"], call["api_base"], call["model"]) == (
        FAKE_KEY,
        provider.api_base,
        provider.litellm_model,
    )
    assert "tools" not in call and "tool_choice" not in call
    assert call["max_tokens"] == request.max_output_tokens
    assert result == StructuredResult(
        content='{"word": "hi"}',
        usage=Usage(input_tokens=7, output_tokens=2, total_tokens=9),
        model_reported=PROVIDER_MODEL,
        finish_reason="stop",
    )


async def test_baseten_structured_calls_keep_retries_off(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, FakeCompletion("{}", USAGE, None))  # type: ignore[arg-type]
    await BASETEN.adapter().complete_structured(_decision_request(BASETEN), STRUCTURED)
    assert fake.calls[0]["allowed_openai_params"] == ["max_retries"]
    # Decided on 2026-12-02: the new tasks send no reasoning_effort (the model default).
    assert "reasoning_effort" not in fake.calls[0]


@pytest.mark.parametrize(
    "usage",
    [None, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}],
    ids=["absent", "all_zero"],
)
async def test_a_structured_call_without_provider_usage_reports_none(
    monkeypatch: pytest.MonkeyPatch, usage: dict[str, int] | None, provider: ProviderCase
) -> None:
    """D13: LiteLLM fills a non-streamed response without usage with zeros (see the
    loopback guard below). A request always has input, so all-zero is not a count."""
    _install(monkeypatch, FakeCompletion("{}", usage, None))  # type: ignore[arg-type]
    result = await provider.adapter().complete_structured(_decision_request(provider), STRUCTURED)
    assert result.usage is None
    assert result.model_reported is None


async def test_a_structured_answer_without_text_is_empty_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, FakeCompletion(None, USAGE, None))  # type: ignore[arg-type]
    result = await OPENAI.adapter().complete_structured(_decision_request(OPENAI), STRUCTURED)
    assert result.content == ""  # the gateway's parse then fails: decision_invalid


async def test_a_structured_answer_without_a_finish_reason_reports_it_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, FakeCompletion("{}", USAGE, None, finish_reason=None))  # type: ignore[arg-type]
    result = await OPENAI.adapter().complete_structured(_decision_request(OPENAI), STRUCTURED)
    assert (result.finish_reason, result.refused) == (None, False)


@pytest.mark.parametrize("key", [None, "", "  "])
async def test_a_structured_call_without_a_key_is_refused_before_the_call(
    monkeypatch: pytest.MonkeyPatch, key: str | None, provider: ProviderCase
) -> None:
    fake = _install(monkeypatch, FakeCompletion("{}", USAGE, None))  # type: ignore[arg-type]
    with pytest.raises(LlmError) as raised:
        await provider.adapter(key).complete_structured(_decision_request(provider), STRUCTURED)
    assert (raised.value.code, raised.value.before_call) == ("provider_key_missing", True)
    assert fake.calls == []


async def test_a_structured_call_maps_provider_errors(
    monkeypatch: pytest.MonkeyPatch, provider: ProviderCase
) -> None:
    error = litellm.exceptions.AuthenticationError(
        message="secret provider text", llm_provider="openai", model="x"
    )
    _install(monkeypatch, error)
    with pytest.raises(LlmError) as raised:
        await provider.adapter().complete_structured(_decision_request(provider), STRUCTURED)
    assert raised.value.code == "provider_auth_failed"
    assert "secret provider text" not in str(raised.value)


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        # M07 A1 (was supported / unsupported / unknown, M02 D9).
        ({"supports_response_schema": True}, "unverified"),
        ({"supports_response_schema": False}, "unknown"),
        ({}, "unknown"),
        (None, "unknown"),
    ],
    ids=["supported", "unsupported", "not_in_map_entry", "unknown_model"],
)
def test_structured_output_support_comes_from_the_local_map(
    monkeypatch: pytest.MonkeyPatch,
    info: dict[str, Any] | None,
    expected: str,
    provider: ProviderCase,
) -> None:
    def get_model_info(model: str) -> dict[str, Any]:
        assert model == provider.litellm_model
        if info is None:
            raise Exception("unknown model")  # LiteLLM raises for a model it does not know
        return info

    monkeypatch.setattr(litellm_common.litellm, "get_model_info", get_model_info)
    # A model without a capability record, so only the map speaks.
    capabilities = litellm_common.model_capabilities(
        provider.name, "model-without-records", provider.litellm_model
    )
    assert capabilities.structured_output == expected


def test_the_default_models_support_structured_output_in_the_pinned_map() -> None:
    """M07 A1 (was ``supported``): the map and the REA-77 records say yes, unverified."""
    assert OPENAI.adapter().model_capabilities(OPENAI.model).structured_output == "unverified"
    assert BASETEN.adapter().model_capabilities(BASETEN.model).structured_output == "unverified"


async def test_loopback_structured_call_reads_the_provider_answer(provider: ProviderCase) -> None:
    body = completion_body(
        '{"word": "hi"}', usage={"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}
    )
    with FakeOpenAI(Reply(body=body)) as server:
        result = await complete_structured(
            model=provider.litellm_model,
            request=_decision_request(provider),
            output=STRUCTURED,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            options=provider.adapter().call_options(_decision_request(provider)),
        )
    assert len(server.requests) == 1
    sent = server.requests[0]
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert "stream" not in sent or sent["stream"] is False
    assert result == StructuredResult(
        content='{"word": "hi"}',
        usage=Usage(input_tokens=11, output_tokens=5, total_tokens=16),
        model_reported=PROVIDER_MODEL,
        finish_reason="stop",
    )


@pytest.mark.parametrize(
    ("body", "finish_reason", "refused"),
    [
        (completion_body('{"word": "h', finish_reason="length"), "length", False),
        (completion_body("", finish_reason="content_filter"), "content_filter", False),
        (completion_body(None, refusal="I can't help with that."), "stop", True),
        (completion_body('{"word": "hi"}', finish_reason="tool_calls"), "other", False),
    ],
    ids=["length", "content_filter", "refusal", "other"],
)
async def test_loopback_structured_call_reports_why_the_answer_ended(
    provider: ProviderCase, body: dict[str, Any], finish_reason: str, refused: bool
) -> None:
    """REA-122: ``finish_reason`` and OpenAI's ``message.refusal`` survive
    LiteLLM 1.111.0's normalization of a non-streamed response. The refusal
    text itself is never kept: only that there was one."""
    with FakeOpenAI(Reply(body=body)) as server:
        result = await complete_structured(
            model=provider.litellm_model,
            request=_decision_request(provider),
            output=STRUCTURED,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            options=provider.adapter().call_options(_decision_request(provider)),
        )
    assert (result.finish_reason, result.refused) == (finish_reason, refused)
    assert "help with that" not in repr(result)


async def test_loopback_guard_litellm_invents_zero_usage_for_a_structured_call() -> None:
    """Guard: litellm 1.111.0 turns a non-streamed response without usage into
    ``0/0/0``. The adapter reads that as unknown. If a LiteLLM upgrade stops
    inventing it, this fails, and the all-zero rule can be revisited."""
    request = _decision_request(OPENAI)
    no_usage = Reply(body=completion_body('{"word": "hi"}'))
    with FakeOpenAI(no_usage, no_usage) as server:
        response = await litellm.acompletion(
            model=OPENAI.litellm_model,
            messages=[m.model_dump() for m in request.messages],
            api_key=FAKE_KEY,
            api_base=server.api_base,
            stream=False,
            num_retries=0,
            max_retries=0,
        )
        result = await complete_structured(
            model=OPENAI.litellm_model,
            request=request,
            output=STRUCTURED,
            api_key=FAKE_KEY,
            api_base=server.api_base,
        )
    assert (response.usage.prompt_tokens, response.usage.completion_tokens) == (0, 0)
    assert result.usage is None


# --- REA-123: LiteLLM's made-up answer for GPT-5's output-limit 400 -------------------


async def test_loopback_guard_litellm_makes_up_an_answer_for_the_output_limit_400() -> None:
    """Guard: litellm 1.111.0 (``build_output_token_limit_response``) does not
    raise this 400. A non-streamed call gets a 200 with ``finish_reason=length``,
    empty content, its local prompt count as ``prompt_tokens`` and 0 output
    tokens; a streamed call gets one ``length`` chunk without usage. If an
    upgrade stops doing this, this fails and the adapter's rule can be revisited."""
    messages = [m.model_dump() for m in _request().messages]
    with FakeOpenAI(output_limit_reply(), output_limit_reply()) as server:
        response = await litellm.acompletion(
            model=OPENAI.litellm_model,
            messages=messages,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            stream=False,
            num_retries=0,
            max_retries=0,
        )
        stream = await litellm.acompletion(
            model=OPENAI.litellm_model,
            messages=messages,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            stream=True,
            stream_options={"include_usage": True},
            num_retries=0,
            max_retries=0,
        )
        finishes = [choice.finish_reason async for chunk in stream for choice in chunk.choices]
    assert len(server.requests) == 2
    (choice,) = response.choices
    assert (choice.finish_reason, choice.message.content) == ("length", "")
    local_count = litellm.token_counter(model=OPENAI.litellm_model, messages=messages)
    assert (response.usage.prompt_tokens, response.usage.completion_tokens) == (local_count, 0)
    assert "length" in finishes
    assert stream.chunks and all(_get_usage(c) is None for c in stream.chunks)


def _get_usage(chunk: Any) -> Any:
    return chunk.get("usage") if isinstance(chunk, dict) else getattr(chunk, "usage", None)


async def test_the_output_limit_400_gives_a_structured_result_with_unknown_usage_and_model(
    provider: ProviderCase,
) -> None:
    """D13: LiteLLM's prompt count is an estimate and its model name is the one
    requested, so neither is reported. The gateway then fails the attempt with
    ``decision_truncated`` (empty content at ``length``)."""
    request = _decision_request(provider)
    with (
        FakeOpenAI(output_limit_reply()) as server,
        structlog.testing.capture_logs() as logs,
    ):
        result = await complete_structured(
            model=provider.litellm_model,
            request=request,
            output=STRUCTURED,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            options=provider.adapter().call_options(request),
        )
    assert len(server.requests) == 1
    assert result == StructuredResult(
        content="", usage=None, model_reported=None, finish_reason="length"
    )
    assert [log for log in logs if log["event"] == "llm_output_limit_synthesized"] == [
        {
            "event": "llm_output_limit_synthesized",
            "log_level": "warning",
            "model": provider.litellm_model,
            "stream": False,
        }
    ]


async def test_the_output_limit_400_gives_a_stream_with_unknown_usage_and_model(
    provider: ProviderCase,
) -> None:
    """The gateway then fails the attempt with ``response_truncated``."""
    with (
        FakeOpenAI(output_limit_reply()) as server,
        structlog.testing.capture_logs() as logs,
    ):
        events = await _loopback(server, provider)
    assert len(server.requests) == 1
    assert not any(isinstance(e, UsageReport | TextDelta) for e in events)
    assert events[-1] == StreamEnd(finish_reason="length", model_reported=None)
    assert [log for log in logs if log["event"] == "llm_output_limit_synthesized"] == [
        {
            "event": "llm_output_limit_synthesized",
            "log_level": "warning",
            "model": provider.litellm_model,
            "stream": True,
        }
    ]


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (
            {"prompt_tokens": 7, "completion_tokens": 0, "total_tokens": 7},
            None,
        ),
        (
            {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8},
            Usage(input_tokens=7, output_tokens=1, total_tokens=8),
        ),
    ],
    ids=["no_output_token", "one_output_token"],
)
async def test_a_length_answer_with_no_output_token_is_not_a_measurement(
    monkeypatch: pytest.MonkeyPatch, usage: dict[str, int], expected: Usage | None
) -> None:
    """REA-123: a provider that stops at the output limit has produced at least
    one output token and says so. ``length`` with 0 output tokens is LiteLLM's
    stand-in, whatever the prompt count says."""
    _install(
        monkeypatch,
        FakeCompletion("", usage, PROVIDER_MODEL, finish_reason="length"),  # type: ignore[arg-type]
    )
    result = await OPENAI.adapter().complete_structured(_decision_request(OPENAI), STRUCTURED)
    assert result.usage == expected
    assert result.model_reported == (None if expected is None else PROVIDER_MODEL)


async def test_zero_output_tokens_at_stop_keep_the_reported_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only ``length`` with 0 output tokens is the made-up answer."""
    usage = {"prompt_tokens": 7, "completion_tokens": 0, "total_tokens": 7}
    _install(monkeypatch, FakeCompletion("", usage, PROVIDER_MODEL))  # type: ignore[arg-type]
    result = await OPENAI.adapter().complete_structured(_decision_request(OPENAI), STRUCTURED)
    assert result.usage == Usage(input_tokens=7, output_tokens=0, total_tokens=7)
    assert result.model_reported == PROVIDER_MODEL


@pytest.mark.parametrize(
    ("chunks", "model"),
    [
        ([_chunk(finish="length")], None),
        ([_chunk("x", finish="length")], PROVIDER_MODEL),
        ([_chunk(finish="length"), _chunk(usage=USAGE)], PROVIDER_MODEL),
        ([_chunk(finish="stop")], PROVIDER_MODEL),
    ],
    ids=["length_alone", "length_after_text", "length_with_usage", "stop_without_text"],
)
async def test_a_stream_that_is_only_a_length_end_has_no_reported_model(
    monkeypatch: pytest.MonkeyPatch, chunks: list[Any], model: str | None
) -> None:
    """A real provider stream at the limit sends text or usage (``include_usage``).
    A lone ``length`` end with neither is LiteLLM's stand-in for the 400."""
    _install(monkeypatch, FakeLiteLLMStream(chunks))
    events = await _collect(OpenAIAdapter(key_provider=lambda: FAKE_KEY).stream(_request()))
    end = events[-1]
    assert isinstance(end, StreamEnd)
    assert end.model_reported == model


async def test_loopback_structured_errors_make_exactly_one_http_attempt(
    provider: ProviderCase,
) -> None:
    replies = (error_reply(503, "overloaded"), Reply(body=completion_body("{}")))
    with FakeOpenAI(*replies) as server, pytest.raises(LlmError) as raised:
        await complete_structured(
            model=provider.litellm_model,
            request=_decision_request(provider),
            output=STRUCTURED,
            api_key=FAKE_KEY,
            api_base=server.api_base,
            options=provider.adapter().call_options(_decision_request(provider)),
        )
    assert len(server.requests) == 1
    assert raised.value.code == "provider_unavailable"


@pytest.mark.parametrize(
    ("hidden", "expected"),
    [
        ({"provider_response_model": "baseten/m-1", "custom_llm_provider": "baseten"}, "m-1"),
        (
            {"provider_response_model": "deepseek-ai/V4", "custom_llm_provider": "baseten"},
            "deepseek-ai/V4",
        ),
        ({"provider_response_model": "gpt-x", "custom_llm_provider": "openai"}, "gpt-x"),
        ({}, None),
    ],
    ids=["litellm_prefix_removed", "model_slash_kept", "no_prefix", "absent"],
)
async def test_the_structured_model_is_the_providers_name(
    monkeypatch: pytest.MonkeyPatch, hidden: dict[str, str], expected: str | None
) -> None:
    completion = FakeCompletion("{}", USAGE, None)
    completion._hidden_params = hidden  # type: ignore[assignment]
    _install(monkeypatch, completion)  # type: ignore[arg-type]
    result = await OPENAI.adapter().complete_structured(_decision_request(OPENAI), STRUCTURED)
    assert result.model_reported == expected
