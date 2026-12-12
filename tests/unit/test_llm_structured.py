"""The gateway's structured call (M02 D9, REA-19), with the fake adapter.

``invoke_structured`` shares the attempt loop with ``stream`` (retries, the
recorded attempt, pre-call refusals: REA-113), so these tests check what is
specific to it: the capability check before any call, the strict JSON schema,
parsing into the schema's model (``decision_invalid`` on failure, no repair
call) and the one 45 s limit of a non-streamed call (decided on 2026-12-02).
"""

import asyncio
import json
from typing import Any

import pytest
import structlog
from pydantic import BaseModel, ConfigDict, Field

from app.interview.domain.decision import InterviewDecision
from app.llm.contracts import (
    AttemptRecord,
    ChatMessage,
    LlmRequest,
    ModelCapabilities,
    ModelConfig,
    PromptRef,
    StructuredOutput,
    Usage,
)
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError
from app.llm.fake import DEMO_DECISION_JSON, FakeLlmAdapter, FakeStructured
from app.llm.gateway import LlmGateway, Timeouts
from app.llm.structured import strict_json_schema
from tests.unit.test_llm_gateway import Clock, VirtualTime

PROMPT = PromptRef(
    prompt_id="decision", prompt_version="1+rules@1+phase.deep_dive@1", prompt_sha256="0" * 64
)
CONFIG = ModelConfig(fast="fast-model", balanced="balanced-model", quality="quality-model")
MESSAGES = [ChatMessage(role="system", content="decide"), ChatMessage(role="user", content="hi")]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    word: str = Field(max_length=10)
    count: int


VALID = Answer(word="ok", count=2)


def make_gateway(
    adapter: FakeLlmAdapter,
    *,
    clock: Clock | None = None,
    records: list[AttemptRecord] | None = None,
    timeouts: Timeouts | None = None,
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
        timeouts=timeouts or Timeouts(),
        sleep=clock.sleep,
        clock=clock,
        rand=lambda: 1.0,
    )


def decision_request(gateway: LlmGateway) -> LlmRequest:
    return gateway.build_request(task="decision", messages=MESSAGES, prompt_ref=PROMPT)


def fake(*structured: FakeStructured | LlmError, **kwargs: Any) -> FakeLlmAdapter:
    return FakeLlmAdapter("openai", script=[], structured=list(structured), **kwargs)


# --- Strict JSON schema -------------------------------------------------------------


def _objects(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            found.append(node)
        for value in node.values():
            found.extend(_objects(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_objects(value))
    return found


def test_the_decision_schema_is_strict_inline_and_keeps_its_limits() -> None:
    schema = strict_json_schema(InterviewDecision)
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text, "inlined for every provider"
    objects = _objects(schema)
    assert len(objects) == 2  # the decision and a coverage update
    for node in objects:
        assert node["additionalProperties"] is False
        assert sorted(node["required"]) == sorted(node["properties"]), "every field required"
    properties = schema["properties"]
    assert properties["assessment_note"]["maxLength"] == 300
    assert properties["response_brief"]["maxLength"] == 500
    assert properties["coverage_updates"]["maxItems"] == 20
    update = properties["coverage_updates"]["items"]
    assert update["properties"]["evidence_message_ids"]["maxItems"] == 10
    assert update["properties"]["status"]["enum"] == ["not_met", "partial", "met"]
    assert properties["hint_level"]["enum"] == [0, 1, 2]
    assert {"type": "null"} in properties["focus_item_id"]["anyOf"]
    assert "reasoning" not in text and "thought" not in text


def test_a_model_that_cannot_be_strict_is_refused() -> None:
    class Loose(BaseModel):
        word: str = "x"  # a default makes the field optional: not strict

    with pytest.raises(ValueError, match="strict"):
        strict_json_schema(Loose)


# --- The structured call ----------------------------------------------------------------


async def test_a_valid_answer_is_parsed_and_recorded_as_one_attempt() -> None:
    usage = Usage(input_tokens=40, output_tokens=12, total_tokens=52)
    adapter = fake(FakeStructured.of(VALID, usage=usage))
    records: list[AttemptRecord] = []
    gateway = make_gateway(adapter, records=records)

    assert await gateway.invoke_structured(decision_request(gateway), Answer) == VALID

    (record,) = records
    assert (record.status, record.error_code, record.usage) == ("succeeded", None, usage)
    assert (record.task, record.profile, record.model_requested) == (
        "decision",
        "fast",
        "fast-model",
    )
    assert record.prompt_ref == PROMPT
    assert record.model_reported == "fake-model"
    assert record.ttft_ms is None
    params = record.params.model_dump()
    assert params["stream"] is False
    assert params["response_format"] == "json_schema"
    assert params["total_timeout_s"] == 45
    assert params["first_chunk_timeout_s"] is None and params["idle_timeout_s"] is None


async def test_the_adapter_gets_the_strict_schema_and_no_tools() -> None:
    adapter = fake(FakeStructured.of(VALID))
    gateway = make_gateway(adapter)
    await gateway.invoke_structured(decision_request(gateway), Answer)
    ((request, output),) = adapter.structured_requests
    assert output == StructuredOutput(name="Answer", json_schema=strict_json_schema(Answer))
    assert "tools" not in request.model_dump()


@pytest.mark.parametrize(
    "content",
    ["not json", '{"word": "ok"}', '{"word": "ok", "count": 2, "extra": 1}', '{"word": "x" , '],
    ids=["not_json", "missing_field", "extra_field", "truncated"],
)
async def test_an_invalid_answer_is_decision_invalid_with_no_second_call(content: str) -> None:
    usage = Usage(input_tokens=40, output_tokens=12, total_tokens=52)
    adapter = fake(FakeStructured(content, usage=usage), FakeStructured.of(VALID))
    records: list[AttemptRecord] = []
    clock = Clock()
    gateway = make_gateway(adapter, records=records, clock=clock)

    with pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)

    error = raised.value
    assert (error.code, error.retryable, error.transient) == ("decision_invalid", True, False)
    assert content not in str(error), "the model's output never reaches the message"
    assert len(adapter.structured_requests) == 1, "no repair call"
    assert clock.sleeps == []
    (record,) = records
    # The provider answered and was paid: its usage is kept.
    assert (record.status, record.error_code, record.usage) == ("failed", "decision_invalid", usage)


async def test_a_limit_overrun_is_decision_invalid_not_truncated() -> None:
    adapter = fake(FakeStructured('{"word": "far too long here", "count": 1}'))
    gateway = make_gateway(adapter)
    with pytest.raises(LlmError, match="did not match") as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)
    assert raised.value.code == "decision_invalid"


# --- Why a structured answer failed (REA-122) -----------------------------------------
#
# Four causes, four codes, each recorded on the attempt (``llm_calls.error_code``)
# and in the ``llm_call_finished`` log line. None quotes the model's output.

CANARY = "CANARY-7f3a"  # in every scripted answer below; must never leave the gateway
CUT_OFF = '{"word": "' + CANARY  # valid JSON up to where the budget ran out


@pytest.mark.parametrize(
    ("answer", "code", "retryable", "user_action"),
    [
        (FakeStructured(CUT_OFF, finish_reason="length"), "decision_truncated", True, "retry"),
        (FakeStructured("", refused=True), "decision_refused", False, "edit_input"),
        (
            FakeStructured(CUT_OFF, finish_reason="content_filter"),
            "content_policy",
            False,
            "edit_input",
        ),
        (FakeStructured(f'{{"word": "{CANARY}"}}'), "decision_invalid", True, "retry"),
    ],
    ids=["truncated", "refused", "content_filter", "schema_mismatch"],
)
async def test_each_failure_cause_has_its_own_code_and_is_recorded(
    answer: FakeStructured, code: str, retryable: bool, user_action: str
) -> None:
    usage = Usage(input_tokens=40, output_tokens=1024, total_tokens=1064)
    answer = FakeStructured(
        answer.content, usage=usage, finish_reason=answer.finish_reason, refused=answer.refused
    )
    adapter = fake(answer, FakeStructured.of(VALID))
    records: list[AttemptRecord] = []
    clock = Clock()
    gateway = make_gateway(adapter, records=records, clock=clock)

    with structlog.testing.capture_logs() as logs, pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)

    error = raised.value
    assert (error.code, error.retryable, error.user_action) == (code, retryable, user_action)
    assert not error.transient, "never retried automatically"
    assert len(adapter.structured_requests) == 1, "no repair call, no automatic retry"
    assert clock.sleeps == []
    (record,) = records
    assert (record.status, record.error_code, record.usage) == ("failed", code, usage)
    assert CANARY not in str(error)
    assert CANARY not in repr(record.model_dump())
    assert CANARY not in repr(logs)


async def test_a_refusal_wins_over_any_content() -> None:
    """OpenAI sets ``refusal`` instead of ``content``; if both came, the answer
    is still a refusal, not something to parse."""
    adapter = fake(FakeStructured(VALID.model_dump_json(), refused=True))
    gateway = make_gateway(adapter)
    with pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)
    assert raised.value.code == "decision_refused"


async def test_a_filtered_answer_is_refused_even_when_it_parses() -> None:
    """A filter stops the answer at an arbitrary point; what came is not the
    model's whole answer, so it is never used."""
    adapter = fake(FakeStructured(VALID.model_dump_json(), finish_reason="content_filter"))
    gateway = make_gateway(adapter)
    with pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)
    assert raised.value.code == "content_policy"


async def test_an_answer_that_parses_at_the_length_limit_is_accepted() -> None:
    """``length`` with a complete, valid answer: the last token closed the JSON."""
    adapter = fake(FakeStructured(VALID.model_dump_json(), finish_reason="length"))
    gateway = make_gateway(adapter)
    assert await gateway.invoke_structured(decision_request(gateway), Answer) == VALID


@pytest.mark.parametrize("finish_reason", ["other", None], ids=["other", "unknown"])
async def test_an_unparsable_answer_without_a_known_cause_is_decision_invalid(
    finish_reason: Any,
) -> None:
    adapter = fake(FakeStructured(CUT_OFF, finish_reason=finish_reason))
    gateway = make_gateway(adapter)
    with pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)
    assert raised.value.code == "decision_invalid"


async def test_a_known_incompatible_model_is_refused_before_any_call() -> None:
    """M07 A1 (was ``unsupported`` from the map): only ``known_incompatible`` refuses."""
    adapter = fake(
        FakeStructured.of(VALID),
        capabilities=ModelCapabilities(structured_output="known_incompatible"),
    )
    records: list[AttemptRecord] = []
    gateway = make_gateway(adapter, records=records)
    with structlog.testing.capture_logs() as logs, pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)
    error = raised.value
    assert (error.code, error.retryable, error.user_action) == (
        "model_capability_missing",
        False,
        "none",
    )
    assert adapter.structured_requests == ()
    assert records == []
    (entry,) = [e for e in logs if e["event"] == "llm_capability_missing"]
    assert (entry["provider"], entry["model"]) == ("openai", "fast-model")
    assert entry["capabilities"] == ["structured_output"]


@pytest.mark.parametrize(("status", "warned"), [("unverified", False), ("unknown", True)])
async def test_an_unverified_or_unknown_model_is_allowed(status: str, warned: bool) -> None:
    """M07 A1: ``unknown`` includes a map that says no; it is no longer refused, and it
    is logged (as M02 D9's ``unknown`` was). ``unverified`` is the normal V1 state."""
    adapter = fake(
        FakeStructured.of(VALID), capabilities=ModelCapabilities(structured_output=status)
    )
    gateway = make_gateway(adapter)
    with structlog.testing.capture_logs() as logs:
        assert await gateway.invoke_structured(decision_request(gateway), Answer) == VALID
    entries = [e for e in logs if e["event"] == "llm_capability_unverified"]
    assert [e["capabilities"] for e in entries] == ([["structured_output"]] if warned else [])
    for entry in entries:
        assert (entry["log_level"], entry["model"]) == ("warning", "fast-model")


async def test_a_transient_failure_is_retried_through_the_shared_loop() -> None:
    adapter = fake(
        AdapterError("down", code="provider_unavailable", transient=True),
        FakeStructured.of(VALID),
    )
    records: list[AttemptRecord] = []
    clock = Clock()
    gateway = make_gateway(adapter, records=records, clock=clock)
    assert await gateway.invoke_structured(decision_request(gateway), Answer) == VALID
    assert clock.sleeps == [1.0]
    assert [(r.attempt, r.status) for r in records] == [(1, "failed"), (2, "succeeded")]


async def test_a_refusal_before_the_call_writes_no_record() -> None:
    refusal = AdapterError("no key", code="provider_key_missing", before_call=True)
    adapter = fake(refusal)
    records: list[AttemptRecord] = []
    gateway = make_gateway(adapter, records=records)
    with pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)
    assert raised.value is refusal
    assert records == []


async def test_a_request_for_another_provider_is_rejected_before_any_call() -> None:
    adapter = fake(FakeStructured.of(VALID))
    gateway = make_gateway(adapter)
    request = decision_request(gateway).model_copy(update={"provider": "baseten"})
    with pytest.raises(ProviderMismatchError):
        await gateway.invoke_structured(request, Answer)
    assert adapter.structured_requests == ()


async def test_a_silent_provider_times_out_after_45_seconds_and_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decided on 2026-12-02: one limit for the whole non-streamed call."""
    time = VirtualTime(monkeypatch)

    class Silent(FakeLlmAdapter):
        async def complete_structured(self, request: LlmRequest, output: StructuredOutput) -> Any:
            self.calls += 1
            time.advance(46)
            await asyncio.Event().wait()

    adapter = Silent("openai", script=[], structured=[])
    adapter.calls = 0
    records: list[AttemptRecord] = []
    gateway = make_gateway(adapter, clock=time, records=records)
    with pytest.raises(LlmError) as raised:
        await gateway.invoke_structured(decision_request(gateway), Answer)
    assert (raised.value.code, raised.value.transient, raised.value.retryable) == (
        "provider_timeout",
        False,
        True,
    )
    assert adapter.calls == 1
    assert time.sleeps == []
    assert [(r.status, r.error_code) for r in records] == [("failed", "provider_timeout")]


async def test_a_cancelled_structured_call_is_recorded_as_cancelled() -> None:
    started = asyncio.Event()

    class Hanging(FakeLlmAdapter):
        async def complete_structured(self, request: LlmRequest, output: StructuredOutput) -> Any:
            started.set()
            await asyncio.Event().wait()

    records: list[AttemptRecord] = []
    gateway = make_gateway(Hanging("openai", script=[], structured=[]), records=records)
    task = asyncio.create_task(gateway.invoke_structured(decision_request(gateway), Answer))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [r.status for r in records] == ["cancelled"]


# --- The fake's structured script -----------------------------------------------------


def test_the_demo_decision_is_a_valid_interview_decision() -> None:
    decision = InterviewDecision.model_validate_json(DEMO_DECISION_JSON)
    assert decision.proposed_action == "ask_question"
    assert decision.coverage_updates == []


async def test_an_exhausted_structured_script_raises() -> None:
    adapter = fake()
    gateway = make_gateway(adapter)
    with pytest.raises(LlmError, match="exhausted"):
        await gateway.invoke_structured(decision_request(gateway), Answer)


async def test_a_stream_only_script_answers_structured_calls_with_the_demo_decision() -> None:
    adapter = FakeLlmAdapter("openai", script=[])
    gateway = make_gateway(adapter)
    first = await gateway.invoke_structured(decision_request(gateway), InterviewDecision)
    second = await gateway.invoke_structured(decision_request(gateway), InterviewDecision)
    assert first == second == InterviewDecision.model_validate_json(DEMO_DECISION_JSON)


# --- The id of the call that answered (M06 D6, REA-58) ----------------------------------


async def test_the_answer_names_the_call_that_gave_it() -> None:
    """After a retried attempt, the id is the successful attempt's, not the first one's."""
    records: list[AttemptRecord] = []
    busy = AdapterError("busy", code="provider_unavailable", transient=True)
    gateway = make_gateway(fake(busy, FakeStructured.of(VALID)), records=records)
    got = await gateway.invoke_structured_call(decision_request(gateway), Answer)
    assert got.answer == VALID
    assert [r.status for r in records] == ["failed", "succeeded"]
    assert got.llm_call_id == records[1].call_id
