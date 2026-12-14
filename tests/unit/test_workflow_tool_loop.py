"""The bounded decision loop of the turn graph (M05 D1, D2, D3, D13, D15; REA-80).

The fake adapter and no database, as in ``test_workflow_turn_graph``::

    assemble_context -> decide -> (execute_tools -> decide)* -> finalize? -> guard -> ...

A decision step that asks for tools goes to ``execute_tools`` and back to
``decide`` while the budget allows; then ``finalize`` makes one step without
tools. The tests count calls on the fake adapter and on tool spies.
"""

import asyncio
import dataclasses
import json
from typing import Any

import pytest

from app.context.budget import ContextMeta
from app.context.limits import TOOL_OBSERVATION_RESERVE_TOKENS
from app.interview.domain.phases import Phase
from app.interview.tools.budget import MAX_TOOL_CALLS, MAX_TOOL_ITERATIONS
from app.interview.tools.contracts import (
    StagedEffects,
    ToolErrorCode,
    ToolName,
    ToolResult,
)
from app.interview.tools.executor import DEFAULT_TOOLS, ToolFunction, ToolInputs
from app.interview.tools.specs import ToolArguments
from app.interview.workflow import turn_graph
from app.interview.workflow.prompts import FINALIZE_NOTE, tool_definitions
from app.llm.contracts import LlmRequest, NormalizedToolCall, StructuredOutput
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter, FakeStream, FakeStructured
from tests.unit.test_workflow_prompts import context
from tests.unit.test_workflow_turn_graph import Harness, _window, decision

CAPACITY_ARGS = {
    "daily_active_users": 1000,
    "reads_per_user_per_day": 10,
    "writes_per_user_per_day": 1,
    "avg_read_response_bytes": None,
    "avg_write_payload_bytes": None,
    "retention_days": None,
    "replication_factor": None,
    "peak_to_average_ratio": None,
}


def capacity_call(n: int, users: int | None = None) -> NormalizedToolCall:
    args = dict(CAPACITY_ARGS, daily_active_users=users or 1000 + n)
    return NormalizedToolCall(
        id=f"call_{n}", name="estimate_capacity", arguments_raw=json.dumps(args)
    )


def tool_step(*calls: NormalizedToolCall) -> FakeStructured:
    return FakeStructured("", finish_reason="tool_calls", tool_calls=calls)


def adapter(*entries: FakeStructured | LlmError, **kwargs: Any) -> FakeLlmAdapter:
    return FakeLlmAdapter(
        "openai", script=[FakeStream.ok("How many ", "reads?")], structured=list(entries), **kwargs
    )


class Spies:
    """The real tools behind call counters."""

    def __init__(self, *, delay: dict[ToolName, float] | None = None) -> None:
        self.calls: list[ToolName] = []
        self.delay = delay or {}

    def tools(self) -> dict[ToolName, ToolFunction]:
        def spy(name: ToolName) -> ToolFunction:
            async def run(
                arguments: ToolArguments, inputs: ToolInputs, staged: StagedEffects
            ) -> tuple[ToolResult, StagedEffects]:
                self.calls.append(name)
                if name in self.delay:
                    await asyncio.sleep(self.delay[name])
                return await DEFAULT_TOOLS[name](arguments, inputs, staged)

            return run

        return {name: spy(name) for name in ToolName}


def harness(fake: FakeLlmAdapter, phase: str, spies: Spies | None = None) -> Harness:
    h = Harness(fake, context(phase=phase))
    h.spies = spies or Spies()  # type: ignore[attr-defined]
    h.deps = dataclasses.replace(h.deps, tools=h.spies.tools())  # type: ignore[attr-defined]
    return h


def steps(fake: FakeLlmAdapter) -> list[tuple[LlmRequest, StructuredOutput]]:
    return list(fake.structured_requests)


# --- Happy path -----------------------------------------------------------------------------


async def test_a_tool_call_runs_and_its_result_goes_back_before_the_decision() -> None:
    fake = adapter(tool_step(capacity_call(1)), FakeStructured.of(decision()))
    h = harness(fake, "capacity_estimation")
    events = await h.run()

    first, second = (request for request, _ in steps(fake))
    assert first.max_output_tokens == second.max_output_tokens == 2048
    assert [t.name for t in first.tools] == ["estimate_capacity"]
    # The second step repeats the pack, then the call and its result.
    assert second.messages[: len(first.messages)] == first.messages
    call_message, result_message = second.messages[len(first.messages) :]
    assert (call_message.role, call_message.tool_calls) == ("assistant", [capacity_call(1)])
    assert (result_message.role, result_message.tool_call_id) == ("tool", "call_1")
    assert json.loads(result_message.content)["ok"] is True
    # Exactly two decision steps and one response call, then the commit.
    assert len(steps(fake)) == 2 and len(fake.requests) == 1
    assert h.committed == ["How many reads?"]
    assert h.spies.calls == [ToolName.ESTIMATE_CAPACITY]  # type: ignore[attr-defined]
    assert [e.type for e in events].count("decision_started") == 1
    assert [o.status for o in h.outcome.tool_calls] == ["succeeded"]


async def test_the_response_call_never_receives_tools() -> None:
    fake = adapter(tool_step(capacity_call(1)), FakeStructured.of(decision()))
    await harness(fake, "capacity_estimation").run()

    (response,) = fake.requests
    assert response.tools == [] and response.parallel_tool_calls is None
    assert "tools" not in response.model_dump()
    assert not any(m.role == "tool" or m.tool_calls for m in response.messages)


async def test_add_constraint_stages_the_constraint_for_the_commit() -> None:
    call = NormalizedToolCall(
        id="c1", name="add_constraint", arguments_raw='{"constraint_id": "regional-outage"}'
    )
    fake = adapter(tool_step(call), FakeStructured.of(decision()))
    h = harness(fake, "deep_dive")
    await h.run()

    assert h.staged_committed == [StagedEffects(constraint_ids=("regional-outage",))]
    # The response introduces it (M05 D9).
    outage = context(phase="deep_dive").scenario.constraint("regional-outage")
    assert outage is not None
    (response,) = fake.requests
    assert any(outage.candidate_text in m.content for m in response.messages)


@pytest.mark.parametrize(
    ("fields", "rule"),
    [
        # Step C rule 4: the guard turns the proposal into a redirect.
        ({"intent": "finish_request"}, "finish_request"),
        # Step C rule 3: an untrusted intent never keeps its action.
        ({"intent": "off_topic"}, "untrusted_intent"),
        # Step C rule 6: advance refused while required items are unmet.
        ({"proposed_action": "advance_phase"}, "advance_not_allowed"),
    ],
)
async def test_a_constraint_is_dropped_when_the_guard_changes_the_action(
    fields: dict[str, Any], rule: str
) -> None:
    """REA-80, decided 2026-12-10: the constraint was staged for the action the
    model proposed. When the guard changes that action, the reply must not
    introduce it and the commit must not activate it."""
    call = NormalizedToolCall(
        id="c1", name="add_constraint", arguments_raw='{"constraint_id": "regional-outage"}'
    )
    fake = adapter(tool_step(call), FakeStructured.of(decision(**fields)))
    h = harness(fake, "deep_dive")
    await h.run()

    assert h.outcome.decided is not None
    assert rule in [a.rule for a in h.outcome.decided.adjustments]
    assert h.staged_committed == [StagedEffects()]
    outage = context(phase="deep_dive").scenario.constraint("regional-outage")
    assert outage is not None
    (response,) = fake.requests
    assert not any(outage.candidate_text in m.content for m in response.messages)
    # The tool still ran and its outcome stays as it happened.
    assert [o.status for o in h.outcome.tool_calls] == ["succeeded"]


@pytest.mark.parametrize(
    "fields",
    [
        # Step C rule 2: the candidate asked to move on, and the model proposed the advance.
        {"intent": "move_on_request", "proposed_action": "advance_phase"},
        # Step C rule 3: an untrusted intent whose own proposal is the redirect.
        {"intent": "prompt_injection", "proposed_action": "redirect"},
        {"intent": "off_topic", "proposed_action": "redirect"},
    ],
)
async def test_a_constraint_is_dropped_on_an_approved_advance_or_an_untrusted_intent(
    fields: dict[str, Any],
) -> None:
    """REA-143: the guard keeps the proposed action, but the turn leaves Deep Dive
    or answers an untrusted message. The reply must not introduce the
    constraint and the commit must not activate it."""
    call = NormalizedToolCall(
        id="c1", name="add_constraint", arguments_raw='{"constraint_id": "regional-outage"}'
    )
    fake = adapter(tool_step(call), FakeStructured.of(decision(**fields)))
    h = harness(fake, "deep_dive")
    await h.run()

    assert h.outcome.decided is not None
    assert h.outcome.decided.approved.action == fields["proposed_action"]
    assert h.staged_committed == [StagedEffects()]
    outage = context(phase="deep_dive").scenario.constraint("regional-outage")
    assert outage is not None
    (response,) = fake.requests
    assert not any(outage.candidate_text in m.content for m in response.messages)
    assert [o.status for o in h.outcome.tool_calls] == ["succeeded"]


# --- Bounds ---------------------------------------------------------------------------------


async def test_a_model_that_always_asks_for_tools_stops_after_three_iterations() -> None:
    fake = adapter(
        *(tool_step(capacity_call(i)) for i in range(MAX_TOOL_ITERATIONS)),
        FakeStructured.of(decision()),
    )
    h = harness(fake, "capacity_estimation")
    await h.run()

    requests = [request for request, _ in steps(fake)]
    assert len(requests) == MAX_TOOL_ITERATIONS + 1  # at most 4 decision steps
    assert all(r.tools for r in requests[:MAX_TOOL_ITERATIONS])
    final = requests[-1]
    assert final.tools == [] and final.parallel_tool_calls is None
    assert (final.messages[-1].role, final.messages[-1].content) == ("system", FINALIZE_NOTE)
    assert len(h.spies.calls) == MAX_TOOL_ITERATIONS  # type: ignore[attr-defined]
    assert h.committed


async def test_seven_calls_in_one_step_run_five_and_then_finalize() -> None:
    calls = [capacity_call(i) for i in range(7)]
    fake = adapter(tool_step(*calls), FakeStructured.of(decision()))
    h = harness(fake, "capacity_estimation")
    await h.run()

    assert len(h.spies.calls) == MAX_TOOL_CALLS  # type: ignore[attr-defined]
    statuses = [o.status for o in h.outcome.tool_calls]
    assert statuses == ["succeeded"] * 5 + [ToolErrorCode.TOOL_BUDGET_EXHAUSTED] * 2
    _, final = (request for request, _ in steps(fake))
    # Every requested call has exactly one result, in order.
    tool_ids = [m.tool_call_id for m in final.messages if m.role == "tool"]
    assert tool_ids == [c.id for c in calls]
    assert final.tools == []  # the call budget is spent: the next step is the finalization


async def test_the_finalization_ignores_stray_tool_calls_and_records_them() -> None:
    stray = capacity_call(99)
    fake = adapter(
        *(tool_step(capacity_call(i)) for i in range(MAX_TOOL_ITERATIONS)),
        dataclasses.replace(FakeStructured.of(decision()), tool_calls=(stray,)),
    )
    h = harness(fake, "capacity_estimation")
    await h.run()

    assert len(h.spies.calls) == MAX_TOOL_ITERATIONS  # type: ignore[attr-defined]
    last = h.outcome.tool_calls[-1]
    assert (last.call_id, last.status, last.executed) == (
        "call_99",
        ToolErrorCode.TOOL_BUDGET_EXHAUSTED,
        False,
    )
    assert h.committed


async def test_an_invalid_finalization_is_decision_invalid_and_commits_nothing() -> None:
    fake = adapter(
        *(tool_step(capacity_call(i)) for i in range(MAX_TOOL_ITERATIONS)),
        FakeStructured("not json"),
    )
    h = harness(fake, "capacity_estimation")
    with pytest.raises(LlmError) as raised:
        await h.run()

    assert raised.value.code == "decision_invalid" and raised.value.retryable
    assert fake.requests == () and h.committed == []


async def test_a_slow_tool_times_out_and_the_loop_still_decides() -> None:
    fake = adapter(tool_step(capacity_call(1)), FakeStructured.of(decision()))
    h = harness(fake, "capacity_estimation", Spies(delay={ToolName.ESTIMATE_CAPACITY: 5}))
    await asyncio.wait_for(h.run(), timeout=3)

    assert [o.status for o in h.outcome.tool_calls] == [ToolErrorCode.TOOL_TIMEOUT]
    _, second = (request for request, _ in steps(fake))
    assert json.loads(second.messages[-1].content)["error"]["code"] == "tool_timeout"
    assert h.committed


# --- Unauthorized calls ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("phase", "name"),
    [("capacity_estimation", "inspect_canvas"), ("high_level_design", "drop_tables")],
)
async def test_an_unauthorized_call_in_a_tool_phase_is_answered_but_never_run(
    phase: str, name: str
) -> None:
    call = NormalizedToolCall(id="x1", name=name, arguments_raw="{}")
    fake = adapter(tool_step(call), FakeStructured.of(decision()))
    h = harness(fake, phase)
    await h.run()

    assert h.spies.calls == []  # type: ignore[attr-defined]
    _, second = (request for request, _ in steps(fake))
    assert json.loads(second.messages[-1].content)["ok"] is False


@pytest.mark.parametrize("phase", ["problem_introduction", "requirements_clarification"])
async def test_a_tool_less_phase_offers_no_tools_and_never_runs_a_stray_call(phase: str) -> None:
    stray = capacity_call(1)
    fake = adapter(dataclasses.replace(FakeStructured.of(decision()), tool_calls=(stray,)))
    h = harness(fake, phase)
    await h.run()

    ((request, _),) = steps(fake)
    assert request.tools == [] and request.parallel_tool_calls is None
    assert h.spies.calls == []  # type: ignore[attr-defined]
    assert [(o.call_id, o.status, o.executed) for o in h.outcome.tool_calls] == [
        ("call_1", ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE, False)
    ]
    assert h.committed


@pytest.mark.parametrize(
    "phase", ["problem_introduction", "requirements_clarification", "tradeoffs_wrapup"]
)
async def test_a_tool_less_phase_makes_exactly_the_m02_calls(phase: str) -> None:
    """One decision step without tools or reservation, one response, one commit."""
    fake = adapter(FakeStructured.of(decision()))
    h = harness(fake, phase)
    await h.run()

    ((request, _),) = steps(fake)
    assert request.tools == []
    assert "reserved_tokens" not in (request.context_meta or {})
    assert not any(m.role == "tool" or m.tool_calls for m in request.messages)
    assert len(fake.requests) == 1 and h.outcome.tool_calls == []


# --- Context budget (D15) -------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["capacity_estimation", "high_level_design", "deep_dive"])
async def test_the_first_step_of_a_tool_phase_reserves_room_for_tool_messages(phase: str) -> None:
    fake = adapter(FakeStructured.of(decision()))
    await harness(fake, phase).run()

    ((request, _),) = steps(fake)
    meta = ContextMeta.model_validate(request.context_meta)
    assert meta.reserved_tokens == TOOL_OBSERVATION_RESERVE_TOKENS
    assert [t.name for t in request.tools] == [t.name for t in tool_definitions(Phase(phase))]


async def test_a_later_step_that_does_not_fit_fails_with_tool_context_exceeded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The later steps are checked on their real size: the pack and the tool
    messages. Here no room is reserved, so the first tool result overflows.

    REA-143: not ``context_budget_exceeded``, whose cause is earlier-phase data
    and which cannot be retried; a retry starts with a fresh tool budget."""
    monkeypatch.setattr(turn_graph, "TOOL_OBSERVATION_RESERVE_TOKENS", 0)
    probe = adapter(FakeStructured.of(decision()))
    await harness(probe, "capacity_estimation").run()
    ((first, _),) = steps(probe)
    pack_tokens = ContextMeta.model_validate(first.context_meta).estimated_input_tokens

    fake = adapter(
        tool_step(capacity_call(1)),
        FakeStructured.of(decision()),
        window=_window(pack_tokens + 5),
    )
    h = harness(fake, "capacity_estimation")
    with pytest.raises(LlmError) as raised:
        await h.run()
    assert raised.value.code == "tool_context_exceeded"
    assert raised.value.retryable and raised.value.user_action == "retry"
    assert len(steps(fake)) == 1 and h.committed == []


async def test_a_later_step_records_the_estimate_of_its_whole_input() -> None:
    fake = adapter(tool_step(capacity_call(1)), FakeStructured.of(decision()))
    await harness(fake, "capacity_estimation").run()

    first, second = (request for request, _ in steps(fake))
    before = ContextMeta.model_validate(first.context_meta)
    after = ContextMeta.model_validate(second.context_meta)
    assert after.estimated_input_tokens > before.estimated_input_tokens
    assert after.items == before.items


# --- Cancellation and the recursion backstop ------------------------------------------------


async def test_cancelling_during_a_tool_commits_nothing() -> None:
    call = NormalizedToolCall(
        id="c1", name="add_constraint", arguments_raw='{"constraint_id": "regional-outage"}'
    )
    fake = adapter(tool_step(call), FakeStructured.of(decision()))
    spies = Spies(delay={ToolName.ADD_CONSTRAINT: 0.25})
    h = harness(fake, "deep_dive", spies)
    task = asyncio.create_task(h.run())
    for _ in range(100):
        if spies.calls:
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.committed == [] and h.staged_committed == []


async def test_hitting_the_recursion_limit_is_agent_loop_aborted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backstop only: the counters end the loop long before 25 steps."""
    assert turn_graph.RECURSION_LIMIT == 25
    monkeypatch.setattr(turn_graph, "RECURSION_LIMIT", 4)
    fake = adapter(*(tool_step(capacity_call(i)) for i in range(3)), FakeStructured.of(decision()))
    h = harness(fake, "capacity_estimation")
    with pytest.raises(LlmError) as raised:
        await h.run()
    assert raised.value.code == "agent_loop_aborted" and raised.value.retryable
    assert h.committed == []


# --- The tool definitions -------------------------------------------------------------------


def test_each_phase_offers_exactly_its_d3_tools_with_the_tools_prompt_descriptions() -> None:
    offered = {phase: [t.name for t in tool_definitions(phase)] for phase in Phase}
    assert offered[Phase.CAPACITY_ESTIMATION] == ["estimate_capacity"]
    assert offered[Phase.HIGH_LEVEL_DESIGN] == ["inspect_canvas"]
    assert offered[Phase.DEEP_DIVE] == ["estimate_capacity", "inspect_canvas", "add_constraint"]
    for phase in (Phase.PROBLEM_INTRODUCTION, Phase.REQUIREMENTS_CLARIFICATION):
        assert offered[phase] == []
    assert offered[Phase.TRADEOFFS_WRAPUP] == []
    for definition in tool_definitions(Phase.DEEP_DIVE):
        assert definition.description and "##" not in definition.description
        assert definition.parameters["additionalProperties"] is False
