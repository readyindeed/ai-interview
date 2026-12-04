"""The gateway's optional attempt tracer (M03 D11; REA-46).

The tracer gets what an attempt sent and received, after its ``llm_calls``
record, so a debug trace can point at that row (``call_id``). Without a tracer
the gateway behaves exactly as before.
"""

import pytest
import structlog

from app.llm.contracts import AttemptRecord, AttemptTrace, Usage
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter, FakeStream, FakeStructured
from app.llm.gateway import AttemptTracer, LlmGateway, Timeouts
from tests.unit.test_llm_gateway import CONFIG, MESSAGES, PROMPT, Clock, transient
from tests.unit.test_llm_structured import VALID, Answer

USAGE = Usage(input_tokens=10, output_tokens=2, total_tokens=12)


def make_gateway(
    adapter: FakeLlmAdapter,
    *,
    records: list[AttemptRecord],
    traces: list[AttemptTrace],
    order: list[str] | None = None,
    record_fails: bool = False,
    tracer: AttemptTracer | None = None,
) -> LlmGateway:
    clock = Clock()

    async def recorder(record: AttemptRecord) -> None:
        if order is not None:
            order.append("record")
        if record_fails:
            raise RuntimeError("database down")
        records.append(record)

    async def default_tracer(trace: AttemptTrace) -> None:
        if order is not None:
            order.append("trace")
        traces.append(trace)

    return LlmGateway(
        "openai",
        adapter,
        model_config=CONFIG,
        recorder=recorder,
        tracer=tracer or default_tracer,
        timeouts=Timeouts(first_chunk_seconds=1, idle_seconds=1, total_seconds=2),
        sleep=clock.sleep,
        clock=clock,
        rand=lambda: 1.0,
    )


async def test_a_streamed_attempt_is_traced_after_its_record_with_the_same_id() -> None:
    records: list[AttemptRecord] = []
    traces: list[AttemptTrace] = []
    order: list[str] = []
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("Hel", "lo", usage=USAGE)])
    gateway = make_gateway(adapter, records=records, traces=traces, order=order)
    request = gateway.build_request(task="response", messages=MESSAGES, prompt_ref=PROMPT)
    _ = [event async for event in gateway.stream(request)]

    assert order == ["record", "trace"]
    (record,), (trace,) = records, traces
    assert trace.call_id == record.call_id
    assert trace.recorded is True
    assert trace.request == request
    assert (trace.status, trace.error_code, trace.response_text) == ("succeeded", None, "Hello")
    assert trace.finish_reason == "stop" and trace.usage == USAGE
    assert trace.validation_failure is None


async def test_every_retried_attempt_is_traced_separately() -> None:
    records: list[AttemptRecord] = []
    traces: list[AttemptTrace] = []
    adapter = FakeLlmAdapter("openai", script=[transient(), FakeStream.ok("ok")])
    gateway = make_gateway(adapter, records=records, traces=traces)
    request = gateway.build_request(task="response", messages=MESSAGES, prompt_ref=PROMPT)
    _ = [event async for event in gateway.stream(request)]

    assert [(t.attempt, t.status, t.error_code) for t in traces] == [
        (1, "failed", "provider_unavailable"),
        (2, "succeeded", None),
    ]
    assert [t.call_id for t in traces] == [r.call_id for r in records]


async def test_a_schema_failure_carries_the_raw_answer_and_the_validation_error() -> None:
    records: list[AttemptRecord] = []
    traces: list[AttemptTrace] = []
    adapter = FakeLlmAdapter("openai", script=[], structured=[FakeStructured('{"word": 1}')])
    gateway = make_gateway(adapter, records=records, traces=traces)
    request = gateway.build_request(task="decision", messages=MESSAGES, prompt_ref=PROMPT)
    with pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(request, Answer)
    assert raised.value.code == "decision_invalid"

    (trace,) = traces
    assert (trace.status, trace.error_code) == ("failed", "decision_invalid")
    assert trace.response_text == '{"word": 1}'
    failure = trace.validation_failure
    assert failure is not None
    assert failure.schema_name == "Answer" and failure.content == '{"word": 1}'
    assert "word" in failure.error


async def test_a_valid_structured_answer_is_traced_without_a_validation_failure() -> None:
    records: list[AttemptRecord] = []
    traces: list[AttemptTrace] = []
    adapter = FakeLlmAdapter("openai", script=[], structured=[FakeStructured.of(VALID)])
    gateway = make_gateway(adapter, records=records, traces=traces)
    request = gateway.build_request(task="decision", messages=MESSAGES, prompt_ref=PROMPT)
    assert await gateway.invoke_structured(request, Answer) == VALID
    (trace,) = traces
    assert trace.status == "succeeded" and trace.response_text == VALID.model_dump_json()
    assert trace.validation_failure is None


async def test_a_failed_record_still_traces_but_without_a_row_to_point_at() -> None:
    traces: list[AttemptTrace] = []
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("ok")])
    gateway = make_gateway(adapter, records=[], traces=traces, record_fails=True)
    request = gateway.build_request(task="response", messages=MESSAGES, prompt_ref=PROMPT)
    _ = [event async for event in gateway.stream(request)]
    (trace,) = traces
    assert trace.recorded is False


async def test_a_failing_tracer_never_fails_the_call() -> None:
    async def broken(trace: AttemptTrace) -> None:
        raise RuntimeError("trace sink down")

    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("ok")])
    gateway = make_gateway(adapter, records=[], traces=[], tracer=broken)
    request = gateway.build_request(task="response", messages=MESSAGES, prompt_ref=PROMPT)
    with structlog.testing.capture_logs() as logs:
        events = [event async for event in gateway.stream(request)]
    assert events  # the call completed
    (entry,) = [e for e in logs if e["event"] == "llm_attempt_trace_failed"]
    assert entry["error_type"] == "RuntimeError"


async def test_a_refusal_before_any_call_is_not_traced() -> None:
    traces: list[AttemptTrace] = []
    adapter = FakeLlmAdapter(
        "openai", script=[LlmError("no key", code="provider_key_missing", before_call=True)]
    )
    gateway = make_gateway(adapter, records=[], traces=traces)
    request = gateway.build_request(task="response", messages=MESSAGES, prompt_ref=PROMPT)
    with pytest.raises(LlmError):
        _ = [event async for event in gateway.stream(request)]
    assert traces == []


async def test_the_validation_error_never_quotes_the_answer() -> None:
    """A long input is shortened in the middle in ``str(ValidationError)``; a
    shortened secret would slip past the exact-match redaction (REA-46)."""
    secret = "SENTINEL-" + "x" * 60 + "-tail-7c1d"
    traces: list[AttemptTrace] = []
    content = '{"word": "' + secret + '", "count": "nope"}'
    adapter = FakeLlmAdapter("openai", script=[], structured=[FakeStructured(content)])
    gateway = make_gateway(adapter, records=[], traces=traces)
    request = gateway.build_request(task="decision", messages=MESSAGES, prompt_ref=PROMPT)
    with pytest.raises(LlmError):
        await gateway.invoke_structured(request, Answer)
    failure = traces[0].validation_failure
    assert failure is not None
    assert "tail-7c1d" not in failure.error and "SENTINEL" not in failure.error
    assert failure.error.splitlines() == [
        "word: String should have at most 10 characters (string_too_long)",
        "count: Input should be a valid integer (int_type)",
    ]
    assert failure.content == content
