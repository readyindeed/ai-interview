"""The LLM Gateway: provider isolation, retries, timeouts and attempt metadata (M01 D9, D10)."""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
import structlog

from app.config import Settings
from app.llm.contracts import (
    AttemptRecord,
    ChatMessage,
    LlmRequest,
    LlmStreamEvent,
    ModelConfig,
    ModelPricing,
    PromptRef,
    ProviderChunk,
    StreamEnd,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError
from app.llm.fake import DEMO_ANSWER, FakeLlmAdapter, FakePause, FakeStream
from app.llm.gateway import LlmGateway, Timeouts, create_gateway
from tests.conftest import SENTINEL_DATABASE_URL

PROMPT = PromptRef(prompt_id="baseline/interviewer", prompt_version="1", prompt_sha256="0" * 64)
CONFIG = ModelConfig.single("gpt-5.4-mini")
MESSAGES = [ChatMessage(role="user", content="hello")]
FAST = Timeouts(first_chunk_seconds=0.2, idle_seconds=0.2, total_seconds=1.0)


def transient(code: str = "provider_unavailable", retry_after: float | None = None) -> LlmError:
    return AdapterError(f"scripted {code}", code=code, transient=True, retry_after=retry_after)  # type: ignore[arg-type]


class Clock:
    """A fake monotonic clock that sleeping advances, so retries take no real time."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_gateway(
    adapter: FakeLlmAdapter,
    *,
    clock: Clock | None = None,
    timeouts: Timeouts = FAST,
    records: list[AttemptRecord] | None = None,
) -> LlmGateway:
    clock = clock or Clock()

    async def recorder(record: AttemptRecord) -> None:
        if records is not None:
            records.append(record)

    return LlmGateway(
        "openai",
        adapter,
        model_config=CONFIG,
        recorder=recorder,
        timeouts=timeouts,
        sleep=clock.sleep,
        clock=clock,
        rand=lambda: 1.0,
    )


def request_for(gateway: LlmGateway) -> LlmRequest:
    return gateway.build_request(task="baseline_response", messages=MESSAGES, prompt_ref=PROMPT)


async def collect(gateway: LlmGateway, request: LlmRequest | None = None) -> list[LlmStreamEvent]:
    return [event async for event in gateway.stream(request or request_for(gateway))]


# --- Requests and provider isolation ------------------------------------------


def test_build_request_uses_the_task_profile_and_the_session_model() -> None:
    gateway = make_gateway(FakeLlmAdapter("openai", script=[]))
    request = request_for(gateway)
    assert (request.provider, request.profile, request.model, request.max_output_tokens) == (
        "openai",
        "balanced",
        "gpt-5.4-mini",
        1024,
    )


def test_an_adapter_for_another_provider_is_rejected() -> None:
    with pytest.raises(ProviderMismatchError):
        LlmGateway("openai", FakeLlmAdapter("baseten", script=[]), model_config=CONFIG)


async def test_a_request_for_another_provider_is_rejected_before_any_call() -> None:
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("x")])
    gateway = make_gateway(adapter)
    with pytest.raises(ProviderMismatchError):
        await collect(gateway, request_for(gateway).model_copy(update={"provider": "baseten"}))
    assert adapter.requests == ()


@pytest.mark.parametrize(
    "update", [{"model": "gpt-5.4"}, {"profile": "quality"}], ids=["model", "profile"]
)
async def test_a_request_that_swaps_model_or_profile_is_rejected(update: dict[str, str]) -> None:
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("x")])
    gateway = make_gateway(adapter)
    with pytest.raises(LlmError, match="does not match the session"):
        await collect(gateway, request_for(gateway).model_copy(update=update))
    assert adapter.requests == ()


async def test_a_successful_stream_passes_through_unchanged() -> None:
    usage = Usage(input_tokens=5, output_tokens=2, total_tokens=7)
    gateway = make_gateway(FakeLlmAdapter("openai", script=[FakeStream.ok("a", "b", usage=usage)]))
    assert await collect(gateway) == [
        TextDelta(text="a"),
        TextDelta(text="b"),
        UsageReport(usage=usage),
        StreamEnd(finish_reason="stop", model_reported="fake-model"),
    ]


# --- Retries (only before the first text delta) --------------------------------


async def test_a_transient_error_is_retried_at_most_twice() -> None:
    clock = Clock()
    adapter = FakeLlmAdapter("openai", script=[transient(), transient(), transient()])
    with pytest.raises(LlmError) as raised:
        await collect(make_gateway(adapter, clock=clock))
    assert raised.value.code == "provider_unavailable"
    assert len(adapter.requests) == 3
    assert clock.sleeps == [1.0, 2.0]  # full jitter with rand() = 1.0: the ceilings


async def test_a_retry_that_succeeds_returns_the_stream() -> None:
    adapter = FakeLlmAdapter("openai", script=[transient(), FakeStream.ok("ok")])
    events = await collect(make_gateway(adapter))
    assert events[0] == TextDelta(text="ok")


async def test_retry_after_is_honoured_and_capped_at_twenty_seconds() -> None:
    clock = Clock()
    script = [transient("provider_rate_limited", 90), FakeStream.ok("ok")]
    await collect(make_gateway(FakeLlmAdapter("openai", script=script), clock=clock))
    assert clock.sleeps == [20.0]


async def test_retries_stop_at_the_thirty_second_total() -> None:
    clock = Clock()
    script = [transient("provider_rate_limited", 20), transient("provider_rate_limited", 20)]
    adapter = FakeLlmAdapter("openai", script=[*script, FakeStream.ok("never")])
    with pytest.raises(LlmError, match="rate_limited"):
        await collect(make_gateway(adapter, clock=clock))
    assert clock.sleeps == [20.0]  # a second 20 s wait would end at 40 s
    assert len(adapter.requests) == 2


@pytest.mark.parametrize(
    "error",
    [
        AdapterError("quota", code="provider_quota_exhausted"),
        AdapterError("auth", code="provider_auth_failed"),
        AdapterError("bad", code="provider_bad_request"),
    ],
)
async def test_errors_that_are_not_transient_are_not_retried(error: LlmError) -> None:
    clock = Clock()
    adapter = FakeLlmAdapter("openai", script=[error, FakeStream.ok("never")])
    with pytest.raises(LlmError) as raised:
        await collect(make_gateway(adapter, clock=clock))
    assert raised.value is error
    assert len(adapter.requests) == 1
    assert clock.sleeps == []


async def test_an_error_after_the_first_delta_is_stream_interrupted_and_not_retried() -> None:
    adapter = FakeLlmAdapter(
        "openai",
        script=[FakeStream((TextDelta(text="Let's"), transient())), FakeStream.ok("never")],
    )
    gateway = make_gateway(adapter)
    seen: list[LlmStreamEvent] = []
    with pytest.raises(LlmError) as raised:
        async for event in gateway.stream(request_for(gateway)):
            seen.append(event)
    assert raised.value.code == "stream_interrupted"
    assert raised.value.transient is False
    assert seen == [TextDelta(text="Let's")]
    assert len(adapter.requests) == 1


# --- A stream that ends cut off or filtered (REA-122) --------------------------------


def _ending(reason: str, *texts: str, usage: Usage | None = None) -> FakeStream:
    steps: list[TextDelta | UsageReport | StreamEnd] = [TextDelta(text=t) for t in texts]
    if usage is not None:
        steps.append(UsageReport(usage=usage))
    steps.append(StreamEnd(finish_reason=reason, model_reported="fake-model"))  # type: ignore[arg-type]
    return FakeStream(tuple(steps))


@pytest.mark.parametrize(
    ("reason", "code", "retryable", "user_action"),
    [
        ("length", "response_truncated", True, "retry"),
        ("content_filter", "content_policy", False, "edit_input"),
    ],
    ids=["length", "content_filter"],
)
async def test_a_stream_that_ends_cut_off_or_filtered_fails_with_its_own_code(
    reason: str, code: str, retryable: bool, user_action: str
) -> None:
    usage = Usage(input_tokens=5, output_tokens=1024, total_tokens=1029)
    adapter = FakeLlmAdapter(
        "openai", script=[_ending(reason, "Half an ans", usage=usage), FakeStream.ok("never")]
    )
    records: list[AttemptRecord] = []
    clock = Clock()
    gateway = make_gateway(adapter, records=records, clock=clock)
    seen: list[LlmStreamEvent] = []
    with pytest.raises(LlmError) as raised:
        async for event in gateway.stream(request_for(gateway)):
            seen.append(event)
    error = raised.value
    # Its own code, not ``stream_interrupted``: the provider ended the stream on purpose.
    assert (error.code, error.retryable, error.user_action) == (code, retryable, user_action)
    assert not error.transient
    assert "Half an ans" not in str(error)
    # The text and the usage passed through; no ``StreamEnd``: the call did not succeed.
    assert seen == [TextDelta(text="Half an ans"), UsageReport(usage=usage)]
    assert len(adapter.requests) == 1, "no automatic retry"
    assert clock.sleeps == []
    (record,) = records
    assert (record.status, record.error_code, record.usage) == ("failed", code, usage)
    assert record.model_reported == "fake-model"


async def test_a_stream_cut_off_before_any_text_is_response_truncated() -> None:
    """Reasoning used up the whole budget: no text at all, still not retried."""
    adapter = FakeLlmAdapter("openai", script=[_ending("length"), FakeStream.ok("never")])
    records: list[AttemptRecord] = []
    gateway = make_gateway(adapter, records=records)
    with pytest.raises(LlmError) as raised:
        await collect(gateway)
    assert raised.value.code == "response_truncated"
    assert len(adapter.requests) == 1
    assert [(r.status, r.error_code) for r in records] == [("failed", "response_truncated")]


@pytest.mark.parametrize("reason", ["stop", "other"])
async def test_a_stream_that_ends_normally_or_for_an_unknown_reason_succeeds(reason: str) -> None:
    adapter = FakeLlmAdapter("openai", script=[_ending(reason, "Done.")])
    events = await collect(make_gateway(adapter))
    assert events[-1] == StreamEnd(finish_reason=reason, model_reported="fake-model")  # type: ignore[arg-type]


async def test_a_content_policy_error_raised_mid_stream_keeps_its_code() -> None:
    """A provider that refuses mid-stream (an error, not a finish reason) also
    keeps ``content_policy``: retrying the same content would not help."""
    refused = AdapterError("refused", code="content_policy")
    adapter = FakeLlmAdapter("openai", script=[FakeStream((TextDelta(text="Hm"), refused))])
    with pytest.raises(LlmError) as raised:
        await collect(make_gateway(adapter))
    assert raised.value.code == "content_policy"


async def test_an_unexpected_adapter_exception_becomes_a_safe_internal_error() -> None:
    class Broken(FakeLlmAdapter):
        async def stream(self, request: LlmRequest) -> AsyncIterator[LlmStreamEvent]:
            raise KeyError("provider said: secret prompt text")
            yield  # pragma: no cover

    with structlog.testing.capture_logs() as logs, pytest.raises(LlmError) as raised:
        await collect(make_gateway(Broken("openai", script=[])))
    assert raised.value.code == "internal_error"
    assert "secret prompt text" not in str(raised.value)
    # The log line names the type only: no message, no traceback (REA-111).
    (entry,) = [e for e in logs if e["event"] == "llm_adapter_unexpected_error"]
    assert entry["error_type"] == "KeyError"
    assert "exc_info" not in entry
    assert "secret prompt text" not in repr(logs)


# --- Refusals before any call (REA-113, decision 1a) ---------------------------------


def key_missing() -> LlmError:
    return AdapterError("no key", code="provider_key_missing", before_call=True)


@pytest.mark.parametrize(
    "refusal",
    [key_missing(), ProviderMismatchError(expected="openai", actual="baseten")],
    ids=["key_missing", "provider_mismatch"],
)
async def test_a_refusal_before_any_call_writes_no_attempt_record(refusal: LlmError) -> None:
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter("openai", script=[refusal, FakeStream.ok("never")])
    gateway = make_gateway(adapter, records=records)
    with structlog.testing.capture_logs() as logs, pytest.raises(LlmError) as raised:
        await collect(gateway)
    assert raised.value is refusal
    assert records == []
    assert len(adapter.requests) == 1, "never retried"
    # Still visible: one log line with the code and the correlation, and no attempt row.
    (entry,) = [e for e in logs if e["event"] == "llm_call_refused"]
    assert entry["error_code"] == refusal.code
    assert (entry["provider"], entry["task"], entry["attempt"]) == (
        "openai",
        "baseline_response",
        1,
    )


def test_a_provider_mismatch_is_always_a_refusal_before_any_call() -> None:
    assert ProviderMismatchError(expected="openai", actual="baseten").before_call is True


def test_errors_are_not_refusals_before_a_call_by_default() -> None:
    assert AdapterError("auth", code="provider_auth_failed").before_call is False


def test_a_refusal_before_any_call_cannot_be_transient() -> None:
    with pytest.raises(ValueError, match="never transient"):
        AdapterError("x", code="provider_unavailable", transient=True, before_call=True)


async def test_attempts_that_reached_the_provider_are_still_recorded_around_a_refusal() -> None:
    """A transient failure is recorded; the retry is refused before its call and is not."""
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter("openai", script=[transient(), key_missing()])
    with pytest.raises(LlmError) as raised:
        await collect(make_gateway(adapter, records=records))
    assert raised.value.code == "provider_key_missing"
    assert [(r.attempt, r.status, r.error_code) for r in records] == [
        (1, "failed", "provider_unavailable")
    ]


async def test_a_refusal_after_the_provider_answered_is_still_recorded() -> None:
    """Defence: an adapter that marks an error as pre-call after a chunk arrived is wrong;
    the attempt did reach the provider, so its row is kept (unknown usage, never dropped)."""
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter("openai", script=[FakeStream((ProviderChunk(), key_missing()))])
    with pytest.raises(LlmError):
        await collect(make_gateway(adapter, records=records))
    assert [(r.status, r.error_code) for r in records] == [("failed", "provider_key_missing")]


# --- Timeouts --------------------------------------------------------------------


async def test_first_chunk_timeout_is_provider_timeout_and_not_retried() -> None:
    clock = Clock()
    adapter = FakeLlmAdapter("openai", script=[FakeStream((FakePause(5),))] * 3)
    with pytest.raises(LlmError) as raised:
        await collect(make_gateway(adapter, clock=clock, timeouts=Timeouts(0.05, 1, 5)))
    assert raised.value.code == "provider_timeout"
    # REA-113: a gateway timeout is never retried automatically; the user may press Retry.
    assert (raised.value.transient, raised.value.retryable) == (False, True)
    assert len(adapter.requests) == 1
    assert clock.sleeps == []


async def test_idle_timeout_is_provider_timeout_and_not_retried_after_text() -> None:
    adapter = FakeLlmAdapter(
        "openai", script=[FakeStream((TextDelta(text="a"), FakePause(5))), FakeStream.ok("never")]
    )
    with pytest.raises(LlmError) as raised:
        await collect(make_gateway(adapter, timeouts=Timeouts(1, 0.05, 5)))
    assert raised.value.code == "provider_timeout"
    assert len(adapter.requests) == 1


async def test_total_timeout_is_provider_timeout() -> None:
    steps = tuple(step for _ in range(20) for step in (TextDelta(text="."), FakePause(0.02)))
    adapter = FakeLlmAdapter("openai", script=[FakeStream(steps)])
    with pytest.raises(LlmError) as raised:
        await collect(make_gateway(adapter, timeouts=Timeouts(1, 1, 0.1)))
    assert raised.value.code == "provider_timeout"


def test_default_timeouts_are_the_d10_numbers() -> None:
    assert Timeouts() == Timeouts(first_chunk_seconds=45, idle_seconds=30, total_seconds=120)


class VirtualTime(Clock):
    """One fake clock for the gateway's retry budget and the event loop's timers.

    ``asyncio.timeout`` reads ``loop.time()``, so the running loop's ``time`` is
    replaced by real time plus ``self.now``. ``advance`` moves both forward at
    once: a timer that is due then fires on the loop's next pass, with no real wait.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__()
        loop = asyncio.get_running_loop()
        real_time = loop.time
        monkeypatch.setattr(loop, "time", lambda: real_time() + self.now)

    def advance(self, seconds: float) -> None:
        self.now += seconds


class SilentProvider(FakeLlmAdapter):
    """Sends ``chunks`` provider chunks, ``every`` virtual seconds apart, then goes silent."""

    def __init__(self, time: VirtualTime, *, chunks: int, every: float, silence: float) -> None:
        super().__init__("openai", script=[])
        self._time, self._chunks, self._every, self._silence = time, chunks, every, silence
        self.calls = 0

    async def stream(self, request: LlmRequest) -> AsyncIterator[LlmStreamEvent]:
        self.calls += 1
        for _ in range(self._chunks):
            self._time.advance(self._every)
            yield ProviderChunk()
        self._time.advance(self._silence)
        await asyncio.Event().wait()  # never answers; only the gateway's timer ends this
        yield ProviderChunk()  # pragma: no cover


@pytest.mark.parametrize(
    ("chunks", "every", "silence"),
    [(0, 0, 46), (1, 1, 31), (5, 25, 0)],
    ids=["first_chunk_45s", "idle_30s", "total_120s"],
)
async def test_a_gateway_timeout_with_the_d10_numbers_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, chunks: int, every: float, silence: float
) -> None:
    """REA-113, decision 2a: no automatic retry after any of the three gateway timeouts.

    With the D10 numbers this matches what the 30 s retry budget allowed anyway
    (every gateway timeout fires at 30 s or later); now it is explicit.
    """
    time = VirtualTime(monkeypatch)
    adapter = SilentProvider(time, chunks=chunks, every=every, silence=silence)
    records: list[AttemptRecord] = []
    gateway = make_gateway(adapter, clock=time, timeouts=Timeouts(), records=records)
    with pytest.raises(LlmError) as raised:
        await collect(gateway)
    assert raised.value.code == "provider_timeout"
    assert (raised.value.transient, raised.value.retryable) == (False, True)
    assert adapter.calls == 1
    assert time.sleeps == []
    assert [(r.status, r.error_code) for r in records] == [("failed", "provider_timeout")]


# --- Cancellation and closing ------------------------------------------------------


async def test_cancellation_propagates_closes_the_stream_and_is_recorded() -> None:
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter(
        "openai", script=[FakeStream((TextDelta(text="a"), FakePause(5), TextDelta(text="b")))]
    )
    gateway = make_gateway(adapter, records=records, timeouts=Timeouts(5, 10, 10))
    started = asyncio.Event()

    async def consume() -> None:
        async for _ in gateway.stream(request_for(gateway)):
            started.set()

    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert adapter.closed_streams == 1
    assert [r.status for r in records] == ["cancelled"]


async def test_a_consumer_that_stops_early_closes_the_adapter_stream() -> None:
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("a", "b", "c")])
    gateway = make_gateway(adapter)
    stream = gateway.stream(request_for(gateway))
    assert await anext(stream) == TextDelta(text="a")
    await stream.aclose()
    assert adapter.closed_streams == 1


# --- Attempt metadata ------------------------------------------------------------


async def test_every_attempt_is_recorded() -> None:
    records: list[AttemptRecord] = []
    usage = Usage(input_tokens=5, output_tokens=1, total_tokens=6)
    adapter = FakeLlmAdapter("openai", script=[transient(), FakeStream.ok("ok", usage=usage)])
    await collect(make_gateway(adapter, records=records))
    failed, succeeded = records
    assert (failed.attempt, failed.status, failed.error_code, failed.usage) == (
        1,
        "failed",
        "provider_unavailable",
        None,
    )
    assert (succeeded.attempt, succeeded.status, succeeded.usage) == (2, "succeeded", usage)
    assert succeeded.adapter == "fake"
    assert succeeded.model_requested == "gpt-5.4-mini"
    assert succeeded.model_reported == "fake-model"
    assert succeeded.prompt_ref == PROMPT
    assert succeeded.ttft_ms is not None
    assert succeeded.latency_ms >= 0


async def test_a_failing_recorder_does_not_fail_the_call() -> None:
    async def broken(_: AttemptRecord) -> None:
        raise RuntimeError("database down")

    gateway = LlmGateway(
        "openai",
        FakeLlmAdapter("openai", script=[FakeStream.ok("ok")]),
        model_config=CONFIG,
        recorder=broken,
    )
    assert (await collect(gateway))[0] == TextDelta(text="ok")


PRICING = ModelPricing(
    input_per_token=Decimal("7.5E-7"),
    cached_input_per_token=Decimal("7.5E-8"),
    output_per_token=Decimal("4.5E-6"),
    source="test-prices",
)
FULL_USAGE = Usage(input_tokens=1000, output_tokens=200, cached_input_tokens=400, total_tokens=1200)


async def test_a_priced_attempt_records_its_estimated_cost_and_source() -> None:
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter(
        "openai", script=[FakeStream.ok("ok", usage=FULL_USAGE)], pricing=PRICING
    )
    await collect(make_gateway(adapter, records=records))
    (record,) = records
    assert record.estimated_cost_usd == Decimal("0.001380")
    assert record.pricing_source == "test-prices"


async def test_an_unpriced_model_records_no_cost_and_no_source() -> None:
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("ok", usage=FULL_USAGE)])
    await collect(make_gateway(adapter, records=records))
    (record,) = records
    assert (record.estimated_cost_usd, record.pricing_source) == (None, None)


async def test_an_attempt_without_usage_records_no_cost_even_when_priced() -> None:
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter(
        "openai", script=[transient(), FakeStream.ok("ok", usage=FULL_USAGE)], pricing=PRICING
    )
    await collect(make_gateway(adapter, records=records))
    failed, succeeded = records
    assert (failed.estimated_cost_usd, failed.pricing_source) == (None, None)
    assert succeeded.estimated_cost_usd == Decimal("0.001380")


async def test_a_failing_price_lookup_records_no_cost_and_does_not_fail_the_call() -> None:
    class BrokenPricing(FakeLlmAdapter):
        def pricing(self, model: str) -> ModelPricing | None:
            raise RuntimeError("cost map broken")

    records: list[AttemptRecord] = []
    adapter = BrokenPricing("openai", script=[FakeStream.ok("ok", usage=FULL_USAGE)])
    events = await collect(make_gateway(adapter, records=records))
    assert events[0] == TextDelta(text="ok")
    (record,) = records
    assert (record.status, record.estimated_cost_usd, record.pricing_source) == (
        "succeeded",
        None,
        None,
    )


async def test_the_record_carries_the_non_sensitive_call_parameters() -> None:
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("ok")])
    gateway = make_gateway(adapter, records=records)
    request = gateway.build_request(
        task="baseline_response", messages=MESSAGES, prompt_ref=PROMPT, max_output_tokens=321
    )
    await collect(gateway, request)
    (record,) = records
    assert record.params.model_dump() == {
        "max_output_tokens": 321,
        "stream": True,
        "response_format": "text",
        "first_chunk_timeout_s": FAST.first_chunk_seconds,
        "idle_timeout_s": FAST.idle_seconds,
        "total_timeout_s": FAST.total_seconds,
    }


# --- Factory (D9, D15) -------------------------------------------------------------


def _settings(**overrides: object) -> Settings:
    return Settings(database_url=SENTINEL_DATABASE_URL, **overrides)  # type: ignore[arg-type]


def test_fake_mode_serves_the_provider_with_a_fake_adapter() -> None:
    gateway = create_gateway(
        settings=_settings(llm_adapter="fake"),
        provider="openai",
        model_config=CONFIG,
        key_provider=lambda: None,
        fake_script=[FakeStream.ok("x")],
    )
    assert (gateway.session_provider, gateway.adapter_name) == ("openai", "fake")


async def test_fake_mode_without_a_script_plays_the_built_in_demo_answer() -> None:
    # REA-66: the running app in fake mode (Compose, E2E) has no test fixtures.
    gateway = create_gateway(
        settings=_settings(llm_adapter="fake"),
        provider="openai",
        model_config=CONFIG,
        key_provider=lambda: None,
    )
    events = await collect(gateway)
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == DEMO_ANSWER
    assert isinstance(events[-1], StreamEnd)


async def test_context_fit_passes_when_the_window_is_unknown() -> None:
    gateway = make_gateway(FakeLlmAdapter("openai", script=[]))
    await gateway.check_context_fit(request_for(gateway))


async def test_context_fit_passes_when_the_adapter_says_it_fits() -> None:
    gateway = make_gateway(FakeLlmAdapter("openai", script=[], fits_context=True))
    await gateway.check_context_fit(request_for(gateway))


async def test_context_fit_refuses_a_request_that_does_not_fit() -> None:
    adapter = FakeLlmAdapter("openai", script=[], fits_context=False)
    gateway = make_gateway(adapter)
    with pytest.raises(LlmError) as caught:
        await gateway.check_context_fit(request_for(gateway))
    assert (caught.value.code, caught.value.retryable, caught.value.user_action) == (
        "context_too_large",
        False,
        "edit_input",
    )
    assert adapter.requests == ()  # nothing was sent


def test_litellm_mode_builds_the_openai_adapter() -> None:
    gateway = create_gateway(
        settings=_settings(), provider="openai", model_config=CONFIG, key_provider=lambda: None
    )
    assert (gateway.session_provider, gateway.adapter_name) == ("openai", "litellm")


@pytest.mark.parametrize("provider", ["anthropic", "fake"])
def test_litellm_mode_has_no_adapter_for_other_providers(provider: str) -> None:
    with pytest.raises(ValueError, match=provider):
        create_gateway(
            settings=_settings(), provider=provider, model_config=CONFIG, key_provider=lambda: None
        )


async def test_keepalive_chunks_reset_the_first_chunk_timer_and_are_not_passed_on() -> None:
    # Gaps of 50 ms against a 300 ms limit; the text comes after about 650 ms.
    steps = tuple(step for _ in range(13) for step in (FakePause(0.05), ProviderChunk()))
    adapter = FakeLlmAdapter(
        "openai",
        script=[FakeStream((*steps, TextDelta(text="hi"), StreamEnd(finish_reason="stop")))],
    )
    events = await collect(make_gateway(adapter, timeouts=Timeouts(0.3, 0.3, 10)))
    assert events == [TextDelta(text="hi"), StreamEnd(finish_reason="stop")]


async def test_a_recorder_failure_after_the_caller_was_cancelled_is_still_logged() -> None:
    """The record write outlives a cancelled caller (shield); its failure must not vanish."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_then_broken(_: AttemptRecord) -> None:
        started.set()
        await release.wait()
        raise RuntimeError("database down")

    gateway = LlmGateway(
        "openai",
        FakeLlmAdapter("openai", script=[FakeStream((TextDelta(text="a"), FakePause(30)))]),
        model_config=CONFIG,
        recorder=slow_then_broken,
    )

    async def consume() -> None:
        await collect(gateway)

    with structlog.testing.capture_logs() as logs:
        task = asyncio.create_task(consume())
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.wait_for(started.wait(), timeout=2)
        # A second cancel while the shielded write runs, as Starlette's cancel scope does:
        # the caller stops waiting and the write goes on alone.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        release.set()
        for _ in range(50):
            await asyncio.sleep(0)
    failures = [log for log in logs if log["event"] == "llm_attempt_record_failed"]
    assert len(failures) == 1
    assert failures[0]["attempt"] == 1


async def test_a_failing_recorder_is_logged_once() -> None:
    async def broken(_: AttemptRecord) -> None:
        raise RuntimeError("database down")

    gateway = LlmGateway(
        "openai",
        FakeLlmAdapter("openai", script=[FakeStream.ok("ok")]),
        model_config=CONFIG,
        recorder=broken,
    )
    with structlog.testing.capture_logs() as logs:
        await collect(gateway)
        await asyncio.sleep(0)
    assert [log["event"] for log in logs].count("llm_attempt_record_failed") == 1
