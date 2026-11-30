"""The scripted fake adapter and its YAML fixtures (M01 D15)."""

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.llm.contracts import (
    ChatMessage,
    LlmRequest,
    LlmStreamEvent,
    ModelPricing,
    PromptRef,
    ProviderChunk,
    StreamEnd,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError
from app.llm.fake import (
    FAKE_PRICING_SOURCE,
    FakeLlmAdapter,
    FakePause,
    FakeStream,
    load_stream_fixture,
    parse_fixture,
    parse_stream_fixture,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "llm_streams"


def _request(provider: str = "openai") -> LlmRequest:
    return LlmRequest(
        provider=provider,
        model="gpt-5.4-mini",
        messages=[ChatMessage(role="user", content="hi")],
        task="baseline_response",
        profile="balanced",
        max_output_tokens=64,
        prompt_ref=PromptRef(prompt_id="baseline/interviewer", prompt_version="1"),
    )


async def _collect(adapter: FakeLlmAdapter, request: LlmRequest) -> list[LlmStreamEvent]:
    return [event async for event in adapter.stream(request)]


async def test_streams_ordered_deltas_then_stream_end() -> None:
    adapter = FakeLlmAdapter(
        "openai", script=[FakeStream.ok("a", "b", usage=Usage(output_tokens=2))]
    )
    events = await _collect(adapter, _request())
    assert events == [
        TextDelta(text="a"),
        TextDelta(text="b"),
        UsageReport(usage=Usage(output_tokens=2)),
        StreamEnd(finish_reason="stop", model_reported="fake-model"),
    ]


async def test_answers_for_its_provider_and_is_always_named_fake() -> None:
    adapter = FakeLlmAdapter("openai", script=[])
    assert (adapter.provider, adapter.name) == ("openai", "fake")


async def test_refuses_a_request_for_another_provider() -> None:
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("x")])
    with pytest.raises(ProviderMismatchError):
        await _collect(adapter, _request("baseten"))


async def test_an_error_entry_is_raised_before_any_event() -> None:
    error = AdapterError("busy", code="provider_unavailable", transient=True)
    adapter = FakeLlmAdapter("openai", script=[error])
    with pytest.raises(LlmError) as raised:
        await _collect(adapter, _request())
    assert raised.value is error


async def test_an_error_step_is_raised_mid_stream() -> None:
    error = AdapterError("cut", code="provider_unavailable", transient=True)
    adapter = FakeLlmAdapter("openai", script=[FakeStream((TextDelta(text="a"), error))])
    seen: list[LlmStreamEvent] = []
    with pytest.raises(LlmError):
        async for event in adapter.stream(_request()):
            seen.append(event)
    assert seen == [TextDelta(text="a")]
    assert adapter.closed_streams == 1


async def test_an_exhausted_script_raises() -> None:
    adapter = FakeLlmAdapter("openai", script=[])
    with pytest.raises(AdapterError, match="exhausted"):
        await _collect(adapter, _request())


async def test_records_every_request() -> None:
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("x")])
    await _collect(adapter, _request())
    assert adapter.requests == (_request(),)


def test_loads_every_fixture() -> None:
    files = sorted(FIXTURES.glob("*.yaml"))
    assert files
    for path in files:
        assert load_stream_fixture(path), path.name


def test_fixture_steps_become_events_errors_and_pauses() -> None:
    script = parse_stream_fixture(
        {
            "schema_version": 1,
            "streams": [
                {"events": [{"text": "a"}, {"pause": 0.5}, {"end": {"finish_reason": "length"}}]},
                {"error": {"code": "provider_rate_limited", "transient": True, "retry_after": 2}},
            ],
        }
    )
    stream, error = script
    assert isinstance(stream, FakeStream)
    assert stream.steps == (
        TextDelta(text="a"),
        FakePause(0.5),
        StreamEnd(finish_reason="length", model_reported="fake-model"),
    )
    assert isinstance(error, LlmError)
    assert (error.code, error.transient, error.retry_after) == ("provider_rate_limited", True, 2)


@pytest.mark.parametrize(
    "data",
    [
        {"schema_version": 2, "streams": [{"events": [{"text": "a"}]}]},
        {"schema_version": 1, "streams": []},
        {"schema_version": 1, "streams": [{"events": [{"text": "a", "pause": 1}]}]},
        {"schema_version": 1, "streams": [{"events": [{}]}]},
        {"schema_version": 1, "streams": [{"events": [{"text": "a"}], "error": {"code": "x"}}]},
        {"schema_version": 1, "streams": [{"error": {"code": "not_a_code"}}]},
        {"schema_version": 1, "streams": [{"events": [{"txt": "a"}]}]},
    ],
)
def test_invalid_fixtures_are_rejected(data: object) -> None:
    with pytest.raises((ValidationError, ValueError)):
        parse_stream_fixture(data)


def test_a_keepalive_step_becomes_a_provider_chunk() -> None:
    (stream,) = parse_stream_fixture(
        {"schema_version": 1, "streams": [{"events": [{"keepalive": True}, {"text": "a"}]}]}
    )
    assert isinstance(stream, FakeStream)
    assert stream.steps == (ProviderChunk(), TextDelta(text="a"))


def test_a_fixture_without_pricing_is_unpriced() -> None:
    fixture = parse_fixture({"schema_version": 1, "streams": [{"events": [{"text": "a"}]}]})
    assert fixture.pricing is None


def test_a_fixture_can_price_its_calls_and_says_they_are_fake_prices() -> None:
    fixture = parse_fixture(
        {
            "schema_version": 1,
            "pricing": {
                "input_per_token": "7.5e-7",
                "cached_input_per_token": "7.5e-8",
                "output_per_token": "4.5e-6",
            },
            "streams": [{"events": [{"text": "a"}]}],
        }
    )
    assert fixture.pricing == ModelPricing(
        input_per_token=Decimal("7.5e-7"),
        cached_input_per_token=Decimal("7.5e-8"),
        output_per_token=Decimal("4.5e-6"),
        source=FAKE_PRICING_SOURCE,
    )
    assert FAKE_PRICING_SOURCE == "fake-fixture"
    assert len(fixture.script) == 1


def test_the_fake_adapter_answers_with_its_scripted_pricing() -> None:
    pricing = ModelPricing(
        input_per_token=Decimal(1), output_per_token=Decimal(2), source=FAKE_PRICING_SOURCE
    )
    assert FakeLlmAdapter("openai", script=[]).pricing("any") is None
    assert FakeLlmAdapter("openai", script=[], pricing=pricing).pricing("any") == pricing
