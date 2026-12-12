"""The gateway's decision step with tools (M05 D4, D14; REA-70), with the fake adapter.

``invoke_decision_step`` is ``invoke_structured`` plus tools: one non-streamed
call that carries both the tools and the strict decision schema. These tests
check what is specific to it:

* how an answer is read: tool calls, a decision, both, neither, and the
  REA-122 causes (refusal, filter, cut-off), in the agreed order;
* the capability check before any call (M07 A1: ``known_incompatible``
  refused, ``unverified`` or ``unknown`` allowed with one warning);
* what the adapter receives (tools, the parallel flag) and what each attempt
  records (``llm_calls.params``);
* the shared attempt loop: a retried step is still one step.

The same answers through the real LiteLLM are in ``test_llm_decision_step_litellm.py``.
"""

import json
from typing import Any
from uuid import uuid4

import pytest
import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.interview.domain.decision import InterviewDecision
from app.llm.contracts import (
    AttemptRecord,
    AttemptTrace,
    ChatMessage,
    DecisionStep,
    LlmRequest,
    ModelCapabilities,
    ModelConfig,
    NormalizedToolCall,
    PromptRef,
    ToolDefinition,
    Usage,
)
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError
from app.llm.fake import FakeLlmAdapter, FakeStream, FakeStructured
from app.llm.gateway import LlmGateway, Timeouts
from tests.outbound_guard import OutboundGuard
from tests.unit.test_llm_gateway import Clock

PROMPT = PromptRef(prompt_id="decision", prompt_version="2+rules@1+tools@1", prompt_sha256="0" * 64)
CONFIG = ModelConfig(fast="fast-model", balanced="balanced-model", quality="quality-model")
MESSAGES = [ChatMessage(role="system", content="decide"), ChatMessage(role="user", content="hi")]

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
OTHER_TOOL = TOOL.model_copy(update={"name": "inspect_canvas"})

ALL_VERIFIED = ModelCapabilities(
    structured_output="verified",
    tool_calling="verified",
    tools_with_structured_output="verified",
    streaming="verified",
    streaming_usage="verified",
    cost_known="verified",
    parallel_tool_calls="verified",
)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    word: str = Field(max_length=10)
    count: int


VALID = Answer(word="ok", count=2)
CALL = NormalizedToolCall(
    id="call_1", name="estimate_capacity", arguments_raw='{"daily_active_users":5}'
)
CALL_2 = NormalizedToolCall(id="call_2", name="inspect_canvas", arguments_raw="{}")
# Cut-off JSON, as a provider might send it: kept exactly as it came.
MALFORMED = NormalizedToolCall(
    id="call_3", name="estimate_capacity", arguments_raw='{"daily_active_users":5'
)


def make_gateway(
    adapter: FakeLlmAdapter,
    *,
    records: list[AttemptRecord] | None = None,
    traces: list[AttemptTrace] | None = None,
    clock: Clock | None = None,
) -> LlmGateway:
    clock = clock or Clock()

    async def recorder(record: AttemptRecord) -> None:
        if records is not None:
            records.append(record)

    async def tracer(trace: AttemptTrace) -> None:
        if traces is not None:
            traces.append(trace)

    return LlmGateway(
        "openai",
        adapter,
        model_config=CONFIG,
        recorder=recorder,
        tracer=tracer if traces is not None else None,
        timeouts=Timeouts(),
        sleep=clock.sleep,
        clock=clock,
        rand=lambda: 1.0,
    )


def decision_request(gateway: LlmGateway) -> LlmRequest:
    return gateway.build_request(task="decision", messages=MESSAGES, prompt_ref=PROMPT)


def fake(*structured: FakeStructured | LlmError, **kwargs: Any) -> FakeLlmAdapter:
    kwargs.setdefault("capabilities", ALL_VERIFIED)
    return FakeLlmAdapter("openai", script=[], structured=list(structured), **kwargs)


def tool_answer(*calls: NormalizedToolCall, content: str = "", **kwargs: Any) -> FakeStructured:
    kwargs.setdefault("finish_reason", "tool_calls")
    return FakeStructured(content, tool_calls=calls, **kwargs)


async def step(
    gateway: LlmGateway,
    *,
    tools: list[ToolDefinition] | None = None,
    parallel_tool_calls: bool = False,
) -> DecisionStep[Answer]:
    return await gateway.invoke_decision_step(
        decision_request(gateway),
        Answer,
        tools=[TOOL] if tools is None else tools,
        parallel_tool_calls=parallel_tool_calls,
    )


# --- Reading the answer -----------------------------------------------------------


async def test_a_tool_call_answer_returns_the_calls_with_their_raw_arguments() -> None:
    adapter = fake(tool_answer(CALL))
    result = await step(make_gateway(adapter))
    assert result.kind == "tool_calls"
    assert result.tool_calls == (CALL,)
    assert result.decision is None
    assert result.ignored_tool_calls == ()


async def test_malformed_arguments_are_kept_raw_and_do_not_fail_the_step() -> None:
    """The gateway never parses arguments: the T07 executor does (``invalid_arguments``)."""
    result = await step(make_gateway(fake(tool_answer(MALFORMED))))
    assert result.tool_calls == (MALFORMED,)
    assert result.tool_calls[0].arguments_raw == '{"daily_active_users":5'


async def test_several_tool_calls_are_kept_in_order() -> None:
    """A provider may send several calls despite ``parallel_tool_calls=false`` (D4)."""
    result = await step(make_gateway(fake(tool_answer(CALL, CALL_2))), tools=[TOOL, OTHER_TOOL])
    assert result.tool_calls == (CALL, CALL_2)


async def test_a_decision_answer_is_validated_against_the_schema() -> None:
    result = await step(make_gateway(fake(FakeStructured.of(VALID))))
    assert result.kind == "decision"
    assert result.decision == VALID
    assert result.tool_calls == ()


async def test_in_a_mixed_answer_the_tool_calls_win_and_the_content_is_only_traced() -> None:
    """D4: the content is discarded; only the opt-in debug trace keeps it."""
    traces: list[AttemptTrace] = []
    content = VALID.model_dump_json()
    adapter = fake(tool_answer(CALL, content=content))
    result = await step(make_gateway(adapter, traces=traces))
    assert result.kind == "tool_calls"
    assert result.decision is None
    (trace,) = traces
    assert trace.response_text == content


async def test_an_invalid_decision_is_decision_invalid_with_no_repair_call() -> None:
    records: list[AttemptRecord] = []
    adapter = fake(FakeStructured('{"word": "ok"}'), FakeStructured.of(VALID))
    with pytest.raises(LlmError) as raised:
        await step(make_gateway(adapter, records=records))
    assert raised.value.code == "decision_invalid"
    assert raised.value.retryable is True
    assert len(adapter.structured_requests) == 1, "no repair call, no automatic retry"
    assert [(r.status, r.error_code) for r in records] == [("failed", "decision_invalid")]


async def test_a_tool_calls_finish_without_content_is_not_decision_invalid() -> None:
    """REA-122 comment: ``finish_reason = tool_calls`` with no content is a tool step."""
    result = await step(make_gateway(fake(tool_answer(CALL, content=""))))
    assert result.tool_calls == (CALL,)


async def test_tool_calls_cut_off_at_the_output_limit_are_decision_truncated() -> None:
    """Agreed for REA-70 (S2): a cut-off call is never handed on, even if its JSON parses."""
    adapter = fake(tool_answer(CALL, finish_reason="length"))
    with pytest.raises(LlmError) as raised:
        await step(make_gateway(adapter))
    assert raised.value.code == "decision_truncated"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (tool_answer(CALL, refused=True), "decision_refused"),
        (tool_answer(CALL, finish_reason="content_filter"), "content_policy"),
        (FakeStructured("", refused=True), "decision_refused"),
        (FakeStructured(VALID.model_dump_json(), finish_reason="content_filter"), "content_policy"),
        (FakeStructured('{"word": "o', finish_reason="length"), "decision_truncated"),
        (FakeStructured("", finish_reason="stop"), "decision_invalid"),
    ],
    ids=[
        "refused_with_calls",
        "filtered_with_calls",
        "refused",
        "filtered",
        "cut_off_decision",
        "empty",
    ],
)
async def test_an_unusable_answer_gets_the_code_of_its_cause(
    answer: FakeStructured, code: str
) -> None:
    """REA-122 order: refusal, filter, then the tool calls, then M02's parse rules."""
    with pytest.raises(LlmError) as raised:
        await step(make_gateway(fake(answer)))
    assert raised.value.code == code


async def test_a_complete_decision_at_the_output_limit_is_used() -> None:
    answer = FakeStructured(VALID.model_dump_json(), finish_reason="length")
    result = await step(make_gateway(fake(answer)))
    assert result.decision == VALID


# --- Tool calls in a call that offered no tools (D3, D13) -------------------------------


async def test_without_tools_a_decision_is_required_and_stray_calls_are_reported() -> None:
    """Finalization and tool-less phases: the calls are never handed on as work,
    only reported, so T07 can record them (``tool_budget_exhausted`` or
    ``tool_not_allowed_in_phase``)."""
    adapter = fake(tool_answer(CALL, content=VALID.model_dump_json(), finish_reason="stop"))
    result = await step(make_gateway(adapter), tools=[])
    assert result.kind == "decision"
    assert result.decision == VALID
    assert result.tool_calls == ()
    assert result.ignored_tool_calls == (CALL,)


async def test_without_tools_stray_calls_and_no_content_are_decision_invalid() -> None:
    with pytest.raises(LlmError) as raised:
        await step(make_gateway(fake(tool_answer(CALL))), tools=[])
    assert raised.value.code == "decision_invalid"


def test_a_decision_step_is_either_tool_calls_or_a_decision() -> None:
    call_id = uuid4()
    with pytest.raises(ValueError, match="exactly one"):
        DecisionStep[Answer](llm_call_id=call_id)
    with pytest.raises(ValueError, match="exactly one"):
        DecisionStep[Answer](llm_call_id=call_id, tool_calls=(CALL,), decision=VALID)


async def test_the_step_names_the_llm_calls_row_of_its_attempt() -> None:
    """T08's ``tool_executions.llm_call_id`` points at the attempt that asked for the tool."""
    records: list[AttemptRecord] = []
    result = await step(make_gateway(fake(tool_answer(CALL)), records=records))
    (record,) = records
    assert result.llm_call_id == record.call_id


# --- What the adapter receives (request shape) -------------------------------------------


async def test_the_adapter_receives_the_tools_the_schema_and_the_parallel_flag() -> None:
    adapter = fake(tool_answer(CALL))
    gateway = make_gateway(adapter)
    await step(gateway, tools=[TOOL, OTHER_TOOL])
    ((request, output),) = adapter.structured_requests
    assert request.tools == [TOOL, OTHER_TOOL]
    assert request.parallel_tool_calls is False
    assert output.name == "Answer"
    assert output.json_schema["additionalProperties"] is False
    assert (request.provider, request.model, request.profile, request.task) == (
        "openai",
        "fast-model",
        "fast",
        "decision",
    )


async def test_without_tools_neither_tools_nor_the_parallel_flag_are_sent() -> None:
    adapter = fake(FakeStructured.of(VALID))
    await step(make_gateway(adapter), tools=[])
    ((request, output),) = adapter.structured_requests
    assert request.tools == []
    assert request.parallel_tool_calls is None
    assert output.name == "Answer", "the schema goes with every decision step"


@pytest.mark.parametrize(
    ("status", "sent"),
    [("verified", False), ("unverified", False), ("unknown", None), ("known_incompatible", None)],
)
async def test_the_parallel_flag_is_sent_only_when_some_source_supports_it(
    status: str, sent: bool | None
) -> None:
    """M07 A1 (was: only ``verified``, REA-70 S1): ``verified`` or ``unverified`` sends
    the flag, as before for a map that says yes; Baseten's map says nothing, so its
    default model still gets none."""
    capabilities = ALL_VERIFIED.model_copy(update={"parallel_tool_calls": status})
    adapter = fake(tool_answer(CALL), capabilities=capabilities)
    await step(make_gateway(adapter))
    ((request, _),) = adapter.structured_requests
    assert request.parallel_tool_calls is sent
    assert request.tools == [TOOL]


async def test_the_callers_tools_replace_any_on_the_request() -> None:
    """Only ``invoke_decision_step`` decides what is offered."""
    adapter = fake(FakeStructured.of(VALID))
    gateway = make_gateway(adapter)
    request = decision_request(gateway).model_copy(
        update={"tools": [TOOL], "parallel_tool_calls": True}
    )
    await gateway.invoke_decision_step(request, Answer, tools=[], parallel_tool_calls=False)
    ((sent, _),) = adapter.structured_requests
    assert (sent.tools, sent.parallel_tool_calls) == ([], None)


async def test_a_step_for_another_task_is_refused_before_any_call() -> None:
    adapter = fake(tool_answer(CALL))
    gateway = make_gateway(adapter)
    request = gateway.build_request(task="summary", messages=MESSAGES, prompt_ref=PROMPT)
    with pytest.raises(LlmError) as raised:
        await gateway.invoke_decision_step(request, Answer, tools=[TOOL])
    assert raised.value.code == "internal_error"
    assert adapter.structured_requests == ()


async def test_a_step_for_another_provider_is_refused_before_any_call() -> None:
    adapter = fake(tool_answer(CALL))
    gateway = make_gateway(adapter)
    request = decision_request(gateway).model_copy(update={"provider": "baseten"})
    with pytest.raises(ProviderMismatchError):
        await gateway.invoke_decision_step(request, Answer, tools=[TOOL])
    assert adapter.structured_requests == ()


async def test_streams_and_plain_structured_calls_never_carry_tools() -> None:
    """D2: the response model never receives tools; M02's structured call neither."""
    adapter = FakeLlmAdapter("openai", script=[FakeStream.ok("x")], structured=[])
    gateway = make_gateway(adapter)
    with_tools = gateway.build_request(
        task="response", messages=MESSAGES, prompt_ref=PROMPT
    ).model_copy(update={"tools": [TOOL]})
    with pytest.raises(LlmError) as raised:
        [event async for event in gateway.stream(with_tools)]
    assert raised.value.code == "internal_error"
    with pytest.raises(LlmError):
        await gateway.invoke_structured(
            decision_request(gateway).model_copy(update={"parallel_tool_calls": False}), Answer
        )
    assert adapter.requests == () and adapter.structured_requests == ()


# --- Capability check (D4, D14) ---------------------------------------------------------


@pytest.mark.parametrize(
    "missing", ["tool_calling", "structured_output", "tools_with_structured_output"]
)
async def test_a_known_incompatible_capability_is_refused_before_any_provider_request(
    missing: str,
) -> None:
    """M07 A1 (was ``unsupported`` from the map): only ``known_incompatible`` refuses."""
    records: list[AttemptRecord] = []
    capabilities = ALL_VERIFIED.model_copy(update={missing: "known_incompatible"})
    adapter = fake(tool_answer(CALL), capabilities=capabilities)
    gateway = make_gateway(adapter, records=records)
    with structlog.testing.capture_logs() as logs, pytest.raises(LlmError) as raised:
        await step(gateway)
    error = raised.value
    assert (error.code, error.retryable, error.user_action) == (
        "model_capability_missing",
        False,
        "none",
    )
    assert error.before_call is True
    assert adapter.structured_requests == (), "no provider request"
    assert records == [], "not a provider attempt (REA-113)"
    (log,) = [entry for entry in logs if entry["event"] == "llm_capability_missing"]
    assert (log["capabilities"], log["model"]) == ([missing], "fast-model")


async def test_incompatible_tools_do_not_block_a_step_without_tools() -> None:
    """Finalization and tool-less phases ask for no tools, so they need none."""
    capabilities = ALL_VERIFIED.model_copy(update={"tool_calling": "known_incompatible"})
    result = await step(
        make_gateway(fake(FakeStructured.of(VALID), capabilities=capabilities)), tools=[]
    )
    assert result.decision == VALID


async def test_an_unknown_capability_proceeds_with_one_warning_and_is_recorded() -> None:
    """M07 A1: ``unknown`` (no source says yes) is logged; ``unverified`` is not."""
    records: list[AttemptRecord] = []
    capabilities = ALL_VERIFIED.model_copy(
        update={
            "tool_calling": "unknown",
            "tools_with_structured_output": "unknown",
            "structured_output": "unverified",
        }
    )
    adapter = fake(tool_answer(CALL), capabilities=capabilities)
    gateway = make_gateway(adapter, records=records)
    with structlog.testing.capture_logs() as logs:
        result = await step(gateway)
    assert result.tool_calls == (CALL,)
    warnings = [entry for entry in logs if entry["event"] == "llm_capability_unverified"]
    assert len(warnings) == 1
    assert warnings[0]["capabilities"] == ["tool_calling", "tools_with_structured_output"]
    (record,) = records
    assert record.params.capabilities == capabilities
    # The session's provider and model, unchanged: no switch for an unverified model.
    ((request, _),) = adapter.structured_requests
    assert (request.provider, request.model, record.model_requested) == (
        "openai",
        "fast-model",
        "fast-model",
    )


async def test_a_model_the_map_says_cannot_do_tools_runs_with_a_warning() -> None:
    """M07 A1 changes M05 D14: LiteLLM's "no" is ``unknown``, not a refusal."""
    capabilities = ALL_VERIFIED.model_copy(update={"tool_calling": "unknown"})
    adapter = fake(tool_answer(CALL), capabilities=capabilities)
    with structlog.testing.capture_logs() as logs:
        result = await step(make_gateway(adapter))
    assert result.tool_calls == (CALL,)
    assert len(adapter.structured_requests) == 1
    assert [e["capabilities"] for e in logs if e["event"] == "llm_capability_unverified"] == [
        ["tool_calling"]
    ]


async def test_a_fully_verified_model_logs_no_capability_warning() -> None:
    with structlog.testing.capture_logs() as logs:
        await step(make_gateway(fake(tool_answer(CALL))))
    assert not [entry for entry in logs if entry["event"].startswith("llm_capability")]


# --- Retries and records (M01) ----------------------------------------------------------


def _transient() -> LlmError:
    return AdapterError("scripted", code="provider_unavailable", transient=True)


async def test_a_transient_error_then_success_is_one_step_with_two_recorded_attempts() -> None:
    records: list[AttemptRecord] = []
    clock = Clock()
    adapter = fake(_transient(), tool_answer(CALL))
    result = await step(make_gateway(adapter, records=records, clock=clock))
    assert result.tool_calls == (CALL,)
    assert [(r.attempt, r.status) for r in records] == [(1, "failed"), (2, "succeeded")]
    assert len(clock.sleeps) == 1, "the M01 retry policy, unchanged"
    assert result.llm_call_id == records[1].call_id


async def test_retries_stay_within_the_m01_limit() -> None:
    records: list[AttemptRecord] = []
    adapter = fake(_transient(), _transient(), _transient(), tool_answer(CALL))
    with pytest.raises(LlmError) as raised:
        await step(make_gateway(adapter, records=records))
    assert raised.value.code == "provider_unavailable"
    assert len(records) == 3, "1 attempt + the 2 retries of RetryPolicy"


async def test_each_attempt_records_the_prompt_and_the_tool_parameters() -> None:
    records: list[AttemptRecord] = []
    usage = Usage(input_tokens=900, output_tokens=40, total_tokens=940)
    adapter = fake(tool_answer(CALL, usage=usage))
    await step(make_gateway(adapter, records=records), tools=[TOOL, OTHER_TOOL])
    (record,) = records
    assert (record.prompt_ref, record.task, record.profile) == (PROMPT, "decision", "fast")
    assert record.usage == usage, "as reported; tool-definition tokens are inside it"
    params = record.params.model_dump(mode="json")
    assert params == {
        "max_output_tokens": 1024,
        "stream": False,
        "response_format": "json_schema",
        "first_chunk_timeout_s": None,
        "idle_timeout_s": None,
        "total_timeout_s": 45,
        "tools_offered": 2,
        "parallel_tool_calls": False,
        # M07 A1 (approved for REA-77): one D4 status per capability, and warnings.
        "capabilities": {
            "structured_output": "verified",
            "tool_calling": "verified",
            "tools_with_structured_output": "verified",
            "streaming": "verified",
            "streaming_usage": "verified",
            "cost_known": "verified",
            "parallel_tool_calls": "verified",
            "warnings": [],
        },
    }


async def test_unknown_usage_stays_unknown() -> None:
    records: list[AttemptRecord] = []
    await step(make_gateway(fake(tool_answer(CALL, usage=None)), records=records))
    assert records[0].usage is None


async def test_other_calls_record_no_tool_parameters() -> None:
    """``llm_calls.params`` of streams and plain structured calls is unchanged."""
    records: list[AttemptRecord] = []
    adapter = FakeLlmAdapter("openai", script=[], structured=[FakeStructured.of(VALID)])
    gateway = make_gateway(adapter, records=records)
    await gateway.invoke_structured(decision_request(gateway), Answer)
    params = records[0].params.model_dump(mode="json")
    assert not {"tools_offered", "parallel_tool_calls", "capabilities"} & set(params)


# --- Privacy and isolation --------------------------------------------------------------

SENTINEL_ARGUMENT = "SENTINEL-tool-argument-91c2"


async def test_raw_arguments_never_reach_a_log_line_or_a_record() -> None:
    records: list[AttemptRecord] = []
    secret_call = NormalizedToolCall(
        id="call_9", name="estimate_capacity", arguments_raw=json.dumps({"x": SENTINEL_ARGUMENT})
    )
    capabilities = ALL_VERIFIED.model_copy(update={"tool_calling": "unknown"})
    adapter = fake(
        _transient(),
        tool_answer(secret_call),
        tool_answer(secret_call, finish_reason="length"),
        capabilities=capabilities,
    )
    gateway = make_gateway(adapter, records=records)
    with structlog.testing.capture_logs() as logs:
        await step(gateway)
        with pytest.raises(LlmError):
            await step(gateway)
    assert logs, "the warning and the retry were logged"
    assert SENTINEL_ARGUMENT not in repr(logs)
    assert SENTINEL_ARGUMENT not in repr(records)


async def test_the_fake_adapter_makes_no_outbound_request(no_outbound: OutboundGuard) -> None:
    adapter = fake(_transient(), tool_answer(CALL), FakeStructured.of(VALID))
    gateway = make_gateway(adapter)
    assert (await step(gateway)).tool_calls == (CALL,)
    assert (await step(gateway, tools=[])).decision == VALID
    no_outbound.assert_no_blocked_attempts()


# --- The scripted fake (D14) --------------------------------------------------------------


async def test_the_fake_plays_a_scripted_sequence_of_steps_in_order() -> None:
    adapter = fake(
        tool_answer(CALL),
        tool_answer(MALFORMED),
        tool_answer(CALL_2, content=VALID.model_dump_json()),
        FakeStructured("{not json"),
        FakeStructured.of(VALID),
    )
    gateway = make_gateway(adapter)
    assert (await step(gateway)).tool_calls == (CALL,)
    assert (await step(gateway)).tool_calls == (MALFORMED,)
    assert (await step(gateway)).tool_calls == (CALL_2,)
    with pytest.raises(LlmError):
        await step(gateway)
    assert (await step(gateway, tools=[])).decision == VALID
    with pytest.raises(LlmError) as raised:
        await step(gateway)
    assert "exhausted" in str(raised.value)


async def test_a_plain_structured_call_never_sees_scripted_tool_calls() -> None:
    adapter = FakeLlmAdapter(
        "openai", script=[], structured=[tool_answer(CALL, content=VALID.model_dump_json())]
    )
    gateway = make_gateway(adapter)
    assert await gateway.invoke_structured(decision_request(gateway), Answer) == VALID


async def test_the_fake_in_demo_mode_answers_a_step_with_the_demo_decision() -> None:
    """Fake mode without a script (Compose, E2E): a step gets a valid decision."""
    adapter = FakeLlmAdapter("openai", script=[])
    gateway = make_gateway(adapter)
    result = await gateway.invoke_decision_step(
        decision_request(gateway), InterviewDecision, tools=[TOOL]
    )
    assert result.kind == "decision"


def test_the_default_fake_capabilities_are_verified() -> None:
    assert FakeLlmAdapter("openai", script=[]).model_capabilities("m") == ALL_VERIFIED


# --- Tool messages in the conversation (REA-70 S3) ------------------------------------------


def test_an_assistant_message_can_carry_tool_calls_and_a_tool_message_answers_one() -> None:
    assistant = ChatMessage(role="assistant", content="", tool_calls=[CALL])
    result = ChatMessage(role="tool", content='{"ok":true}', tool_call_id="call_1")
    assert assistant.tool_calls == [CALL]
    assert result.tool_call_id == "call_1"


@pytest.mark.parametrize(
    "fields",
    [
        {"role": "tool", "content": "{}"},
        {"role": "user", "content": "x", "tool_call_id": "call_1"},
        {"role": "user", "content": "x", "tool_calls": [CALL.model_dump()]},
        {"role": "system", "content": "x", "tool_calls": [CALL.model_dump()]},
    ],
    ids=["tool_without_id", "id_on_user", "calls_on_user", "calls_on_system"],
)
def test_tool_fields_belong_to_their_roles_only(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ChatMessage.model_validate(fields)


def test_a_tool_definition_needs_a_provider_safe_name() -> None:
    with pytest.raises(ValidationError):
        ToolDefinition(name="bad name!", description="x", parameters={"type": "object"})


def test_the_fake_token_estimate_counts_tool_call_arguments() -> None:
    """The M03 budget check sees the earlier calls of the turn (D15)."""
    adapter = FakeLlmAdapter("openai", script=[])
    plain = ChatMessage(role="assistant", content="")
    with_call = ChatMessage(role="assistant", content="", tool_calls=[CALL])
    assert adapter.count_tokens("m", [with_call]).tokens > adapter.count_tokens("m", [plain]).tokens
