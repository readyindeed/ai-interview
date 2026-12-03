"""The decision-first turn graph (M02 D8), with the fake adapter and no database.

``assemble_context -> decide -> guard -> (respond | fail) -> commit``, compiled
once without a checkpointer. The database edges are replaced: the assembler
returns a fixed context and ``commit`` records the reply.
"""

import asyncio
import uuid
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Any

import anyio
import pytest

from app.content.loader import CANARY_PATTERN
from app.interview.domain.decision import InterviewDecision, TurnDecisionRecord
from app.interview.domain.guards import ACTION_BRIEF
from app.interview.events import EventSequencer, TurnEvent
from app.interview.turn_commit import CommittedTurn
from app.interview.workflow.context import TurnContext
from app.interview.workflow.turn_graph import (
    TURN_GRAPH,
    TurnDeps,
    TurnOutcome,
    run_graph,
)
from app.llm.contracts import AttemptRecord, Correlation, ModelConfig, StreamEnd, TextDelta
from app.llm.errors import AdapterError, LlmError
from app.llm.fake import FakeLlmAdapter, FakePause, FakeStream, FakeStructured
from app.llm.gateway import LlmGateway
from tests.unit.test_workflow_prompts import KNOWLEDGE_LINE, context

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
CONFIG = ModelConfig(fast="fast-model", balanced="balanced-model", quality="quality-model")


# What the fake commit returns; the graph only passes it on to the runner.
COMMITTED = CommittedTurn(
    assistant_message_id=uuid.UUID(int=99),
    state_version=2,
    phase_change=None,
    state=None,  # type: ignore[arg-type]
)


def decision(**fields: Any) -> InterviewDecision:
    values: dict[str, Any] = {
        "intent": "answer",
        "proposed_action": "ask_question",
        "coverage_updates": [],
        "focus_item_id": None,
        "hint_level": 0,
        "assessment_note": "Fine.",
        "response_brief": "Ask about the read/write ratio.",
    }
    values.update(fields)
    return InterviewDecision.model_validate(values)


class FixedAssembler:
    def __init__(self, ctx: TurnContext) -> None:
        self.ctx = ctx

    async def assemble(self, *, turn_id: uuid.UUID, now: datetime) -> TurnContext:
        assert turn_id == self.ctx.turn_id
        assert now == NOW
        return self.ctx


class Harness:
    def __init__(self, adapter: FakeLlmAdapter, ctx: TurnContext | None = None) -> None:
        self.adapter = adapter
        self.ctx = ctx or context()
        self.records: list[AttemptRecord] = []
        self.committed: list[str] = []
        self.records_committed: list[TurnDecisionRecord] = []
        self.outcome = TurnOutcome()

        async def recorder(record: AttemptRecord) -> None:
            self.records.append(record)

        async def commit(reply: str, record: TurnDecisionRecord) -> CommittedTurn:
            self.committed.append(reply)
            self.records_committed.append(record)
            return COMMITTED

        self.events = EventSequencer(self.ctx.turn_id)
        self.deps = TurnDeps(
            gateway=LlmGateway("openai", adapter, model_config=CONFIG, recorder=recorder),
            assembler=FixedAssembler(self.ctx),
            events=self.events,
            usage_events=lambda: [],
            commit=commit,
            correlation=Correlation(session_id=self.ctx.session_id, turn_id=self.ctx.turn_id),
            now=NOW,
            outcome=self.outcome,
        )

    async def run(self) -> list[TurnEvent]:
        return [event async for event in run_graph(self.deps)]


def fake(*decisions: FakeStructured | LlmError, streams: list[Any] | None = None) -> FakeLlmAdapter:
    return FakeLlmAdapter(
        "openai",
        script=streams if streams is not None else [FakeStream.ok("How many ", "redirects?")],
        structured=list(decisions),
    )


async def test_a_normal_turn_is_one_structured_call_then_one_stream() -> None:
    harness = Harness(fake(FakeStructured.of(decision())))
    events = await harness.run()

    assert [e.type for e in events] == [
        "decision_started",
        "response_started",
        "message_delta",
        "message_delta",
    ]
    assert [e.data.text for e in events if e.type == "message_delta"] == ["How many ", "redirects?"]  # type: ignore[union-attr]
    ((decision_request, output),) = harness.adapter.structured_requests
    (response_request,) = harness.adapter.requests
    assert (decision_request.task, decision_request.profile, decision_request.model) == (
        "decision",
        "fast",
        "fast-model",
    )
    assert output.name == "InterviewDecision"
    assert (response_request.task, response_request.profile, response_request.model) == (
        "response",
        "balanced",
        "balanced-model",
    )
    # D8: the response call never gets tools; the request shape has no such field.
    assert "tools" not in response_request.model_dump()
    assert [r.task for r in harness.records] == ["decision", "response"]
    assert harness.committed == ["How many redirects?"]
    assert harness.outcome.committed is COMMITTED


async def test_the_commit_gets_the_proposal_the_approved_action_and_the_adjustments() -> None:
    """D6: ``turns.decision`` keeps what the model proposed apart from what the
    guards approved (shape approved on 2026-12-02)."""
    proposed = decision(proposed_action="advance_phase", assessment_note="Too early.")
    harness = Harness(fake(FakeStructured.of(proposed)))
    await harness.run()
    (record,) = harness.records_committed
    assert record.decision == proposed
    assert record.approved.action == "ask_question"
    assert [(a.rule, a.original, a.applied) for a in record.adjustments] == [
        ("advance_not_allowed", "advance_phase", "ask_question"),
        ("changed_action_brief", proposed.response_brief, ACTION_BRIEF),
    ]
    assert record.approved.response_brief == ACTION_BRIEF


async def test_each_call_sees_only_what_d10_allows() -> None:
    harness = Harness(fake(FakeStructured.of(decision())))
    await harness.run()
    ((decision_request, _),) = harness.adapter.structured_requests
    (response_request,) = harness.adapter.requests
    decision_text = "\n".join(m.content for m in decision_request.messages)
    response_text = "\n".join(m.content for m in response_request.messages)
    assert KNOWLEDGE_LINE in decision_text
    assert KNOWLEDGE_LINE not in response_text
    assert CANARY_PATTERN.search(decision_text + response_text) is None
    assert "Ask about the read/write ratio." in response_text
    assert decision_request.prompt_ref.prompt_id == "decision"
    assert response_request.prompt_ref.prompt_id == "response"


async def test_the_guard_decides_what_the_response_is_told() -> None:
    """``advance_phase`` with required items unmet becomes ``ask_question`` (D4)."""
    harness = Harness(fake(FakeStructured.of(decision(proposed_action="advance_phase"))))
    await harness.run()
    (response_request,) = harness.adapter.requests
    system = response_request.messages[0].content
    assert "## Approved action\n\n`ask_question`" in system
    assert "# Phase rules: Requirements clarification" in system
    # REA-45: the brief was written for the refused advance, so it never arrives.
    assert ACTION_BRIEF in system
    assert "Ask about the read/write ratio." not in system


async def test_an_invalid_decision_fails_the_turn_before_any_response_call() -> None:
    harness = Harness(fake(FakeStructured('{"intent": "answer"}')))
    seen: list[TurnEvent] = []
    with pytest.raises(LlmError) as raised:
        async for event in run_graph(harness.deps):
            seen.append(event)
    assert (raised.value.code, raised.value.retryable) == ("decision_invalid", True)
    assert [e.type for e in seen] == ["decision_started"]
    assert harness.adapter.requests == ()
    assert len(harness.adapter.structured_requests) == 1, "no repair call"
    assert harness.committed == []


async def test_a_model_without_structured_output_fails_before_any_call() -> None:
    adapter = FakeLlmAdapter("openai", script=[], structured=[], structured_support="unsupported")
    harness = Harness(adapter)
    with pytest.raises(LlmError) as raised:
        await harness.run()
    assert raised.value.code == "model_capability_missing"
    assert adapter.structured_requests == () and adapter.requests == ()
    assert harness.records == []


async def test_a_response_failure_commits_nothing() -> None:
    broken = FakeStream((TextDelta(text="Part"), AdapterError("x", code="provider_unavailable")))
    harness = Harness(fake(FakeStructured.of(decision()), streams=[broken]))
    with pytest.raises(LlmError) as raised:
        await harness.run()
    assert raised.value.code == "stream_interrupted"
    assert harness.committed == []


@pytest.mark.parametrize(
    ("reason", "code"),
    [("length", "response_truncated"), ("content_filter", "content_policy")],
    ids=["length", "content_filter"],
)
async def test_a_reply_cut_off_or_filtered_commits_nothing(reason: str, code: str) -> None:
    """REA-122: a reply the provider ended early is not a completed turn. The
    user saw part of it, and Retry (by hand) is the way on; no call is added."""
    cut = FakeStream(
        (TextDelta(text="Half a "), StreamEnd(finish_reason=reason, model_reported="m"))  # type: ignore[arg-type]
    )
    harness = Harness(fake(FakeStructured.of(decision()), streams=[cut, FakeStream.ok("never")]))
    with pytest.raises(LlmError) as raised:
        await harness.run()
    assert raised.value.code == code
    assert harness.committed == []
    assert len(harness.adapter.requests) == 1
    assert [(r.task, r.status, r.error_code) for r in harness.records] == [
        ("decision", "succeeded", None),
        ("response", "failed", code),
    ]


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (FakeStructured('{"intent": "ans', finish_reason="length"), "decision_truncated"),
        (FakeStructured("", refused=True), "decision_refused"),
        (FakeStructured('{"intent": "ans', finish_reason="content_filter"), "content_policy"),
    ],
    ids=["length", "refused", "content_filter"],
)
async def test_a_decision_that_failed_for_a_known_cause_makes_no_response_call(
    answer: FakeStructured, code: str
) -> None:
    harness = Harness(fake(answer))
    with pytest.raises(LlmError) as raised:
        await harness.run()
    assert raised.value.code == code
    assert harness.adapter.requests == ()
    assert harness.committed == []


async def test_a_failed_response_still_reports_the_guarded_decision_in_memory() -> None:
    """REA-45 review: the eval runner reads what the decision and the guard
    produced even when the response fails. Nothing of it is committed."""
    proposed = decision(proposed_action="advance_phase")
    broken = FakeStream((AdapterError("x", code="provider_unavailable"),))
    harness = Harness(fake(FakeStructured.of(proposed), streams=[broken]))
    with pytest.raises(LlmError):
        await harness.run()
    assert harness.committed == []
    assert harness.outcome.committed is None
    decided = harness.outcome.decided
    assert decided is not None
    assert decided.decision == proposed
    assert decided.approved.action == "ask_question"
    assert [a.rule for a in decided.adjustments] == ["advance_not_allowed", "changed_action_brief"]


async def test_the_committed_record_is_the_guarded_one() -> None:
    harness = Harness(fake(FakeStructured.of(decision())))
    await harness.run()
    assert harness.records_committed == [harness.outcome.decided]


async def test_an_invalid_decision_leaves_nothing_decided() -> None:
    harness = Harness(fake(FakeStructured("not json")))
    with pytest.raises(LlmError):
        await harness.run()
    assert harness.outcome.decided is None


async def test_an_empty_reply_commits_nothing() -> None:
    harness = Harness(fake(FakeStructured.of(decision()), streams=[FakeStream.ok()]))
    with pytest.raises(LlmError) as raised:
        await harness.run()
    assert raised.value.code == "internal_error"
    assert harness.committed == []


def test_the_graph_has_the_d8_nodes_and_no_checkpointer() -> None:
    assert TURN_GRAPH.checkpointer is None
    nodes = set(TURN_GRAPH.get_graph().nodes) - {"__start__", "__end__"}
    assert nodes == {"assemble_context", "decide", "guard", "respond", "fail", "commit"}
    edges = {(e.source, e.target) for e in TURN_GRAPH.get_graph().edges}
    assert {
        ("__start__", "assemble_context"),
        ("assemble_context", "decide"),
        ("decide", "guard"),
        ("guard", "respond"),
        ("guard", "fail"),
        ("respond", "commit"),
        ("commit", "__end__"),
    } <= edges


async def test_cancelling_the_consumer_the_anyio_way_cancels_the_running_call() -> None:
    """Starlette cancels a disconnected response through an anyio cancel scope,
    which cancels every later ``await`` in the cancelled task again. LangGraph's
    own cleanup awaits, so run inline it never reaches the running node: the
    provider stream would stay open and its attempt unrecorded. ``run_graph``
    runs the graph in its own task, which gets one ordinary cancellation."""
    slow = FakeStream((TextDelta(text="Hello"), FakePause(30), TextDelta(text="never")))
    harness = Harness(fake(FakeStructured.of(decision()), streams=[slow]))
    seen: list[str] = []

    async def consume() -> None:
        async with aclosing(run_graph(harness.deps)) as events:
            async for event in events:
                seen.append(event.type)

    async with anyio.create_task_group() as group:
        group.start_soon(consume)
        for _ in range(200):
            if "message_delta" in seen:
                break
            await anyio.sleep(0.01)
        group.cancel_scope.cancel()

    for _ in range(100):  # the record write is shielded and may finish just after
        if len(harness.records) == 2:
            break
        await anyio.sleep(0.01)
    assert [(r.task, r.status) for r in harness.records] == [
        ("decision", "succeeded"),
        ("response", "cancelled"),
    ]
    assert harness.adapter.closed_streams == 1
    assert harness.committed == []


async def test_a_graph_task_that_ends_without_a_result_fails_instead_of_hanging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of REA-19: if the graph's task stops with a cancellation the caller did
    not cause, ``run_graph`` must not wait for an event that never comes."""
    from app.interview.workflow import turn_graph

    class Vanishing:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            raise asyncio.CancelledError
            yield  # pragma: no cover

    monkeypatch.setattr(turn_graph, "TURN_GRAPH", Vanishing())
    harness = Harness(fake(FakeStructured.of(decision())))
    with pytest.raises(RuntimeError, match="ended without a result"):
        await asyncio.wait_for(harness.run(), timeout=5)
