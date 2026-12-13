"""The scripted fake adapter and its YAML fixtures (M01 D15)."""

import json
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.context.summaries import PhaseSummaryOutput
from app.llm.contracts import (
    ChatMessage,
    Correlation,
    LlmRequest,
    LlmStreamEvent,
    ModelPricing,
    NormalizedToolCall,
    PromptRef,
    ProviderChunk,
    StreamEnd,
    StructuredOutput,
    StructuredResult,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError
from app.llm.fake import (
    DEMO_ANSWER,
    DEMO_SUMMARY_JSON,
    FAKE_PRICING_SOURCE,
    FakeLlmAdapter,
    FakePause,
    FakeScriptBook,
    FakeStream,
    FakeStructured,
    load_fixture,
    load_stream_fixture,
    parse_fixture,
    parse_stream_fixture,
)
from app.llm.gateway import ScriptedStep, load_fake_script

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "llm_streams"


def _request(provider: str = "openai") -> LlmRequest:
    return LlmRequest(
        provider=provider,
        model="gpt-5.4-mini",
        messages=[ChatMessage(role="user", content="hi")],
        task="baseline_response",
        profile="balanced",
        max_output_tokens=64,
        prompt_ref=PromptRef(
            prompt_id="baseline/interviewer", prompt_version="1", prompt_sha256="0" * 64
        ),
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


# --- FakeScriptBook: APP_FAKE_SCRIPT (REA-86) ------------------------------------------


def _session_request(session_id: uuid.UUID | None) -> LlmRequest:
    return _request().model_copy(update={"correlation": Correlation(session_id=session_id)})


async def _texts(adapter: FakeLlmAdapter, session_id: uuid.UUID | None) -> str:
    try:
        events = await _collect(adapter, _session_request(session_id))
    except LlmError as error:
        return f"error:{error.code}"
    return "".join(e.text for e in events if isinstance(e, TextDelta))


async def test_every_session_plays_the_book_from_its_start_then_the_demo() -> None:
    book = FakeScriptBook([FakeStream.ok("one"), LlmError("refused", code="provider_unavailable")])
    adapter = FakeLlmAdapter("openai", book=book)
    first, second = uuid.uuid4(), uuid.uuid4()
    assert await _texts(adapter, first) == "one"
    assert await _texts(adapter, second) == "one"  # its own start, not the next entry
    assert await _texts(adapter, first) == "error:provider_unavailable"
    assert await _texts(adapter, first) == DEMO_ANSWER  # the book ran out
    assert await _texts(adapter, first) == DEMO_ANSWER
    assert await _texts(adapter, second) == "error:provider_unavailable"


async def test_the_book_is_shared_by_every_adapter() -> None:
    """The app builds one adapter per turn attempt; the position must survive that."""
    book = FakeScriptBook([FakeStream.ok("one"), FakeStream.ok("two")])
    session = uuid.uuid4()
    assert await _texts(FakeLlmAdapter("openai", book=book), session) == "one"
    assert await _texts(FakeLlmAdapter("openai", book=book), session) == "two"


async def test_calls_without_a_session_share_one_position() -> None:
    book = FakeScriptBook([FakeStream.ok("one")])
    adapter = FakeLlmAdapter("openai", book=book)
    assert await _texts(adapter, None) == "one"
    assert await _texts(adapter, None) == DEMO_ANSWER


def test_the_book_carries_the_fixture_pricing() -> None:
    fixture = load_fixture(FIXTURES / "e2e_session.yaml")
    book = FakeScriptBook.from_fixture(fixture)
    adapter = FakeLlmAdapter("openai", book=book)
    pricing = adapter.pricing("any-model")
    assert pricing is not None
    assert pricing.source == FAKE_PRICING_SOURCE


def test_an_adapter_takes_a_script_or_a_book_not_both() -> None:
    with pytest.raises(ValueError, match="script or a book"):
        FakeLlmAdapter("openai", script=[FakeStream.ok("a")], book=FakeScriptBook([]))
    with pytest.raises(ValueError, match="script or a book"):
        FakeLlmAdapter("openai")


async def test_the_e2e_fixture_fails_first_after_text_then_answers_with_usage() -> None:
    """``e2e_session.yaml`` drives the browser E2E: the first call breaks after text
    (the gateway reports ``stream_interrupted``, retryable), the retry streams an
    answer with usage."""
    fixture = load_fixture(FIXTURES / "e2e_session.yaml")
    adapter = FakeLlmAdapter("openai", book=FakeScriptBook.from_fixture(fixture))
    session = uuid.uuid4()
    first: list[LlmStreamEvent] = []
    with pytest.raises(LlmError) as raised:
        async for event in adapter.stream(_session_request(session)):
            first.append(event)
    assert any(isinstance(e, TextDelta) for e in first)
    assert raised.value.transient
    second = await _collect(adapter, _session_request(session))
    assert any(isinstance(e, UsageReport) for e in second)
    assert isinstance(second[-1], StreamEnd)


def test_a_fixture_can_script_decisions() -> None:
    """REA-19: structured answers in their own list, as json, raw content or an error."""
    from app.llm.fake import FakeStructured, parse_fixture

    fixture = parse_fixture(
        {
            "schema_version": 1,
            "streams": [{"events": [{"text": "hi"}]}],
            "decisions": [
                {"json": {"a": 1}, "usage": {"input_tokens": 3}},
                {"content": "not json"},
                {"error": {"code": "provider_unavailable", "transient": True}},
            ],
        }
    )
    first, second, third = fixture.decisions
    assert first == FakeStructured('{"a": 1}', usage=Usage(input_tokens=3))
    assert second == FakeStructured("not json")
    assert isinstance(third, LlmError) and third.code == "provider_unavailable"


def test_a_fixture_can_script_why_a_decision_ended() -> None:
    """REA-122: a decision can end cut off, filtered or refused."""
    from app.llm.fake import FakeStructured, parse_fixture

    fixture = parse_fixture(
        {
            "schema_version": 1,
            "streams": [{"events": [{"text": "hi"}]}],
            "decisions": [
                {"content": '{"a": ', "finish_reason": "length"},
                {"content": "", "refused": True},
            ],
        }
    )
    cut, refused = fixture.decisions
    assert cut == FakeStructured('{"a": ', finish_reason="length")
    assert refused == FakeStructured("", refused=True)
    assert FakeStructured("x").finish_reason == "stop", "a scripted answer ends normally"


def test_a_decision_needs_exactly_one_kind() -> None:
    from app.llm.fake import parse_fixture

    with pytest.raises((ValidationError, ValueError)):  # as for streams
        parse_fixture(
            {
                "schema_version": 1,
                "streams": [{"events": [{"text": "hi"}]}],
                "decisions": [{"json": {"a": 1}, "content": "x"}],
            }
        )


async def test_load_fake_script_can_put_decisions_before_the_fixture_s_own() -> None:
    """REA-45: the eval runner plays each case's decision through the public
    gateway loader, never through ``app.llm.fake`` (the D1 boundary)."""
    from app.llm.contracts import StructuredOutput
    from app.llm.gateway import load_fake_script

    book = load_fake_script(FIXTURES / "e2e_session.yaml", decisions=['{"case": 1}'])
    adapter = FakeLlmAdapter("openai", book=book)
    session = uuid.uuid4()
    output = StructuredOutput(name="Any", json_schema={})
    first = await adapter.complete_structured(_session_request(session), output)
    second = await adapter.complete_structured(_session_request(session), output)
    assert first.content == '{"case": 1}'
    fixture_first = load_fixture(FIXTURES / "e2e_session.yaml").decisions[0]
    assert isinstance(fixture_first, FakeStructured)
    assert second.content == fixture_first.content
    # The streams and the fake pricing are the fixture's: its first stream breaks.
    assert await _texts(adapter, session) == "error:provider_unavailable"
    assert book.pricing is not None and book.pricing.source == FAKE_PRICING_SOURCE


def test_load_fake_script_without_decisions_is_the_fixture() -> None:
    from app.llm.gateway import load_fake_script

    book = load_fake_script(FIXTURES / "baseline_ok.yaml")
    assert len(book) == len(load_fixture(FIXTURES / "baseline_ok.yaml").script)


# --- The demo summary (REA-31) ------------------------------------------------------


def _summary_request(session_id: uuid.UUID | None) -> LlmRequest:
    return _request().model_copy(
        update={
            "task": "summary",
            "profile": "fast",
            "correlation": Correlation(session_id=session_id),
        }
    )


def _decision_request(session_id: uuid.UUID | None) -> LlmRequest:
    return _request().model_copy(
        update={
            "task": "decision",
            "profile": "fast",
            "correlation": Correlation(session_id=session_id),
        }
    )


async def test_a_book_answers_a_summary_call_with_the_demo_summary_and_keeps_its_decisions() -> (
    None
):
    """M03 D5 in fake mode: the first turn of a new phase makes a summary call.
    In the running app (a book, or the demo) it gets a valid demo summary and
    never takes a scripted decision, so the E2E fixture's decisions stay in order."""
    output = StructuredOutput(name="Any", json_schema={})
    scripted = FakeStructured('{"scripted": 1}')
    adapter = FakeLlmAdapter("openai", book=FakeScriptBook([], decisions=[scripted]))
    session = uuid.uuid4()

    summary = await adapter.complete_structured(_summary_request(session), output)
    decision = await adapter.complete_structured(_decision_request(session), output)

    assert PhaseSummaryOutput.model_validate_json(summary.content).facts == []
    assert summary.content == DEMO_SUMMARY_JSON
    assert summary.usage is None  # unknown, never invented
    assert decision.content == '{"scripted": 1}'


async def test_a_book_with_summaries_plays_them_per_session_then_the_demo_summary() -> None:
    """REA-126: the retention eval gives each case's fake summaries to the book, like
    ``decisions``. They answer summary calls only, in order, per session; the
    decisions keep their own order."""
    output = StructuredOutput(name="Any", json_schema={})
    book = FakeScriptBook(
        [],
        decisions=[FakeStructured('{"decision": 1}')],
        summaries=[FakeStructured('{"summary": 1}'), FakeStructured('{"summary": 2}')],
    )
    adapter = FakeLlmAdapter("openai", book=book)
    first, second = uuid.uuid4(), uuid.uuid4()

    played = [
        (await adapter.complete_structured(request, output)).content
        for request in (
            _summary_request(first),
            _summary_request(first),
            _decision_request(first),
            _summary_request(first),
            _summary_request(second),
        )
    ]

    assert played == [
        '{"summary": 1}',
        '{"summary": 2}',
        '{"decision": 1}',
        DEMO_SUMMARY_JSON,
        '{"summary": 1}',
    ]


def test_load_fake_script_passes_summaries_to_the_book() -> None:
    book = load_fake_script(
        FIXTURES / "decision_eval_reply.yaml", decisions=['{"d": 1}'], summaries=['{"s": 1}']
    )
    assert book.next_summary(None) == FakeStructured('{"s": 1}')
    assert book.next_decision(None) == FakeStructured('{"d": 1}')


def test_load_fake_script_plays_tool_call_steps_in_order_with_decisions() -> None:
    """REA-92: the tool eval scripts a model asking for tools through the public
    loader: a ``ScriptedStep`` is a tool-call answer (``finish_reason="tool_calls"``),
    with content a mixed one; a string a raw structured answer."""
    call = NormalizedToolCall(id="call-1", name="estimate_capacity", arguments_raw="{}")
    book = load_fake_script(
        FIXTURES / "decision_eval_reply.yaml",
        decisions=[ScriptedStep((call,)), ScriptedStep((call,), content='{"m": 1}'), '{"d": 1}'],
    )
    assert book.next_decision(None) == FakeStructured(
        "", finish_reason="tool_calls", tool_calls=(call,)
    )
    assert book.next_decision(None) == FakeStructured(
        '{"m": 1}', finish_reason="tool_calls", tool_calls=(call,)
    )
    assert book.next_decision(None) == FakeStructured('{"d": 1}')


def test_a_scripted_step_needs_a_tool_call() -> None:
    with pytest.raises(ValueError, match="at least one tool call"):
        ScriptedStep(())


async def test_the_demo_adapter_answers_a_summary_call_with_the_demo_summary() -> None:
    output = StructuredOutput(name="Any", json_schema={})
    adapter = FakeLlmAdapter("openai", script=[])
    result = await adapter.complete_structured(_summary_request(None), output)
    assert result.content == DEMO_SUMMARY_JSON


async def test_a_strict_structured_script_plays_a_summary_call_in_order() -> None:
    """Tests script the summary answer themselves: a strict script is never skipped."""
    output = StructuredOutput(name="Any", json_schema={})
    adapter = FakeLlmAdapter("openai", script=[], structured=[FakeStructured("{}")])
    result = await adapter.complete_structured(_summary_request(None), output)
    assert result.content == "{}"


# --- The responder hook (M06 A14, REA-58) ---------------------------------------


def _ask(text: str) -> LlmRequest:
    return _request().model_copy(update={"messages": [ChatMessage(role="user", content=text)]})


SCHEMA = StructuredOutput(name="Answer", json_schema={})


async def test_a_responder_picks_the_answer_from_the_request_whatever_the_order() -> None:
    answers = {"a": FakeStructured("for a"), "b": FakeStructured("for b")}
    adapter = FakeLlmAdapter(
        "openai", script=[], structured=[], responder=lambda r: answers[r.messages[0].content]
    )
    contents = [(await adapter.complete_structured(_ask(q), SCHEMA)).content for q in "ba"]
    assert contents == ["for b", "for a"]
    assert [r.messages[0].content for r, _ in adapter.structured_requests] == ["b", "a"]


async def test_a_responder_can_fail_a_call_or_leave_it_to_the_script() -> None:
    error = AdapterError("busy", code="provider_unavailable", transient=True)
    adapter = FakeLlmAdapter(
        "openai",
        script=[],
        structured=[FakeStructured("scripted")],
        responder=lambda r: error if r.messages[0].content == "fail" else None,
    )
    with pytest.raises(LlmError) as raised:
        await adapter.complete_structured(_ask("fail"), SCHEMA)
    assert raised.value is error
    assert (await adapter.complete_structured(_ask("other"), SCHEMA)).content == "scripted"


# --- report answers in book and demo mode (M06 A14, REA-73) ------------------------------------


def _report_request(task: str, criterion_id: str | None = None) -> LlmRequest:
    """A report call as the report prompts build it: the criterion in the last message."""
    last = f"## Criterion `{criterion_id}`: Title\n\nJudge it." if criterion_id else "Synthesize."
    return _request().model_copy(
        update={
            "task": task,
            "profile": "quality",
            "messages": [
                ChatMessage(role="system", content="rules"),
                ChatMessage(role="user", content="evidence"),
                ChatMessage(role="system", content=last),
            ],
            "correlation": Correlation(session_id=uuid.uuid4()),
        }
    )


def _answer(entry: object) -> dict[str, object]:
    assert isinstance(entry, StructuredResult)
    parsed: dict[str, object] = json.loads(entry.content)
    return parsed


REPORT_FIXTURE = {
    "schema_version": 1,
    "streams": [{"events": [{"text": "hi"}]}],
    "reports": {
        "criteria": {
            "requirements": {
                "json": {
                    "criterion_id": "requirements",
                    "rationale": "Asked about scale.",
                    "status": "scored",
                    "score": 3,
                    "evidence_refs": [{"kind": "message", "alias": "M1"}],
                }
            },
            "capacity": {"error": {"code": "provider_timeout", "transient": False}},
        },
        "synthesis": {
            "json": {"strengths": [], "weaknesses": [], "recommendations": []},
        },
    },
}


async def test_a_book_answers_each_criterion_by_its_id_in_any_order() -> None:
    """Parallel criterion calls have no order (A14): the answer follows the request."""
    book = FakeScriptBook.from_fixture(parse_fixture(REPORT_FIXTURE))
    adapter = FakeLlmAdapter("openai", book=book)
    output = StructuredOutput(name="criterion_result", json_schema={})
    for _ in range(2):  # the same answer every time: a resumed job asks again
        scored = await adapter.complete_structured(
            _report_request("report_criterion_eval", "requirements"), output
        )
        assert _answer(scored)["score"] == 3
    with pytest.raises(LlmError) as raised:
        await adapter.complete_structured(
            _report_request("report_criterion_eval", "capacity"), output
        )
    assert raised.value.code == "provider_timeout"
    synthesis = await adapter.complete_structured(_report_request("report_synthesis"), output)
    assert _answer(synthesis) == {"strengths": [], "weaknesses": [], "recommendations": []}


async def test_an_unscripted_criterion_gets_insufficient_evidence_for_its_own_id() -> None:
    output = StructuredOutput(name="criterion_result", json_schema={})
    for adapter in (
        FakeLlmAdapter("openai", book=FakeScriptBook([FakeStream.ok("hi")])),  # a book
        FakeLlmAdapter("openai", script=[]),  # demo mode: the app without a script
    ):
        answer = _answer(
            await adapter.complete_structured(
                _report_request("report_criterion_eval", "trade-offs"), output
            )
        )
        assert answer == {
            "criterion_id": "trade-offs",
            "rationale": "Fake evaluation. No provider was called.",
            "status": "insufficient_evidence",
            "score": None,
            "evidence_refs": [],
        }
        synthesis = _answer(
            await adapter.complete_structured(_report_request("report_synthesis"), output)
        )
        assert synthesis == {"strengths": [], "weaknesses": [], "recommendations": []}


async def test_report_answers_leave_the_decisions_of_a_book_in_place() -> None:
    fixture = dict(REPORT_FIXTURE, decisions=[{"content": "first decision"}])
    adapter = FakeLlmAdapter("openai", book=FakeScriptBook.from_fixture(parse_fixture(fixture)))
    output = StructuredOutput(name="x", json_schema={})
    session = uuid.uuid4()
    await adapter.complete_structured(_report_request("report_synthesis"), output)
    decision = await adapter.complete_structured(
        _session_request(session).model_copy(update={"task": "decision"}), output
    )
    assert decision.content == "first decision"


def test_the_e2e_fixture_scripts_report_answers() -> None:
    fixture = load_fixture(FIXTURES / "e2e_session.yaml")
    assert fixture.reports is not None
    assert fixture.reports.criteria
    assert fixture.reports.synthesis is not None


def test_load_fake_script_can_script_report_answers_per_criterion() -> None:
    """REA-79: the report eval gives each case its own report answers through the
    public loader, in place of the fixture's, without importing ``app.llm.fake``."""
    from app.llm.gateway import ScriptedReports

    book = load_fake_script(
        FIXTURES / "e2e_session.yaml",
        reports=ScriptedReports(criteria={"requirements": '{"r": 1}'}, synthesis='{"s": 1}'),
    )
    requirements = _report_request("report_criterion_eval", "requirements")
    assert book.reports.answer(requirements) == FakeStructured('{"r": 1}')
    # Not scripted: the fixture's answers are replaced, so the demo answer.
    capacity = json.loads(
        book.reports.answer(_report_request("report_criterion_eval", "capacity")).content
    )
    assert capacity["status"] == "insufficient_evidence"
    assert book.reports.answer(_report_request("report_synthesis")) == FakeStructured('{"s": 1}')


def test_a_single_pass_call_takes_the_next_scripted_decision_of_a_book() -> None:
    """REA-79: the single-pass baseline is not matched by criterion; a book plays it
    from its ordered structured answers, so the eval scripts it as a decision."""
    from app.llm.fake import REPORT_TASKS

    assert "report_single_pass_eval" not in REPORT_TASKS


def test_a_fixture_can_script_a_tool_step() -> None:
    """REA-88: a decision step that asks for tools, so the browser E2E can run a tool
    turn. The fields are ``NormalizedToolCall``'s; ``arguments_raw`` stays a string."""
    from app.llm.contracts import NormalizedToolCall
    from app.llm.fake import FakeStructured, parse_fixture

    call = {"id": "call_1", "name": "estimate_capacity", "arguments_raw": '{"a": 1}'}
    fixture = parse_fixture(
        {
            "schema_version": 1,
            "streams": [{"events": [{"text": "hi"}]}],
            "decisions": [
                {"content": "", "finish_reason": "tool_calls", "tool_calls": [call]},
                {"json": {"a": 1}},
            ],
        }
    )
    step, final = fixture.decisions
    assert step == FakeStructured(
        "", finish_reason="tool_calls", tool_calls=(NormalizedToolCall(**call),)
    )
    # Without ``tool_calls`` a decision is what it was before (backward compatible).
    assert final == FakeStructured('{"a": 1}')


@pytest.mark.parametrize(
    "tool_calls",
    [
        [{"id": "", "name": "estimate_capacity", "arguments_raw": "{}"}],
        [{"id": "call_1", "name": "estimate_capacity"}],
        [{"id": "call_1", "name": "estimate_capacity", "arguments_raw": "{}", "x": 1}],
    ],
)
def test_a_scripted_tool_call_is_validated(tool_calls: object) -> None:
    from app.llm.fake import parse_fixture

    with pytest.raises((ValidationError, ValueError)):
        parse_fixture(
            {
                "schema_version": 1,
                "streams": [{"events": [{"text": "hi"}]}],
                "decisions": [{"content": "", "tool_calls": tool_calls}],
            }
        )
