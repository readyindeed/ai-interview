"""The context-managed turn against real PostgreSQL, keyless (M03 D1, D4, D5, D10, D13, D14,
A5, A6; REA-31).

Each turn runs the real runner and turn graph: the lazy phase summary at turn
start, the policy-built decision and response packs, the D8 budget with the
D10 compression order, and the ``llm_calls`` rows with their ``context_meta``.
The provider is the fake adapter; each turn attempt gets its own, scripted
after Tx1 stored the candidate message, so a summary answer can cite the real
ids of the messages it summarizes.
"""

import asyncio
import json
import uuid
from collections.abc import Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import CONTENT_DIR, ScenarioCatalog, load_catalog
from app.context.budget import compute_budget
from app.context.limits import SAFETY_MARGIN_PERCENT, TASK_MAX_OUTPUT_TOKENS
from app.context.summaries import PhaseSummaryRow
from app.interview import service
from app.interview.domain.decision import InterviewDecision
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase, content_phase
from app.interview.events import TurnEvent
from app.interview.models import InterviewSession, Message, Turn
from app.interview.workflow import runner
from app.llm.contracts import LlmRequest, ModelConfig, ModelWindow, Usage
from app.llm.errors import LlmError
from app.llm.fake import FAKE_MODEL_WINDOW, FakeLlmAdapter, FakeStream, FakeStructured
from app.llm.gateway import LlmGateway
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

PHASES = list(INTERVIEW_PHASE_ORDER)
USAGE = Usage(input_tokens=500, output_tokens=40, total_tokens=540)


@pytest.fixture(scope="module")
def catalog() -> ScenarioCatalog:
    return load_catalog(CONTENT_DIR)


# --- Scripted answers -------------------------------------------------------------------


def decision(intent: str = "answer", action: str = "ask_question", **fields: Any) -> FakeStructured:
    values: dict[str, Any] = {
        "intent": intent,
        "proposed_action": action,
        "coverage_updates": [],
        "focus_item_id": None,
        "hint_level": 0,
        "assessment_note": "Fine.",
        "response_brief": "Ask the next question.",
    }
    values.update(fields)
    return FakeStructured.of(InterviewDecision.model_validate(values), usage=USAGE)


def move_on() -> FakeStructured:
    return decision("move_on_request", "advance_phase", response_brief="Open the next part.")


def seed_fact(phase: Phase) -> str:
    return f"SEEDFACT-{phase.value}: the candidate fixed a number in this phase."


def summary(
    phase: Phase, evidence: Sequence[uuid.UUID], *, usage: Usage | None = None
) -> FakeStructured:
    return FakeStructured(
        json.dumps(
            {
                "schema_version": 1,
                "summary_text": f"SUMMARY-{phase.value}: what happened in this phase.",
                "facts": [
                    {
                        "kind": "estimate",
                        "statement": seed_fact(phase),
                        "value": 42,
                        "evidence_message_ids": [str(i) for i in evidence],
                    }
                ],
            }
        ),
        usage=usage,
    )


def reply(text: str = "What would you do next?") -> FakeStream:
    return FakeStream.ok(text, usage=USAGE)


# --- Driving a session through the runner -------------------------------------------------


@dataclass
class Turned:
    turn_id: uuid.UUID
    events: list[TurnEvent]
    adapter: FakeLlmAdapter

    @property
    def types(self) -> list[str]:
        return [event.type for event in self.events]

    @property
    def last(self) -> TurnEvent:
        return self.events[-1]

    def requests(self, task: str) -> list[LlmRequest]:
        structured = [request for request, _ in self.adapter.structured_requests]
        streamed = list(self.adapter.requests)
        return [r for r in [*structured, *streamed] if r.task == task]


@dataclass
class Driver:
    sessionmaker: Maker
    session_id: uuid.UUID
    model_config: ModelConfig
    # Every message the session committed, in order, as (role, content).
    committed: list[tuple[str, str]] = field(default_factory=list)

    async def begin(self, content: str) -> service.BegunTurn:
        return await service.begin_turn(
            self.sessionmaker,
            session_id=self.session_id,
            client_turn_id=uuid.uuid4(),
            content=content,
            workflow_version=runner.WORKFLOW_VERSION,
        )

    async def retry(self, turn_id: uuid.UUID) -> service.BegunTurn:
        return await service.begin_retry(
            self.sessionmaker,
            session_id=self.session_id,
            turn_id=turn_id,
            workflow_version=runner.WORKFLOW_VERSION,
        )

    async def run(
        self,
        begun: service.BegunTurn,
        structured: Sequence[FakeStructured | LlmError],
        streams: Sequence[FakeStream] = (),
        *,
        window: ModelWindow = FAKE_MODEL_WINDOW,
        adapter: FakeLlmAdapter | None = None,
    ) -> Turned:
        adapter = adapter or FakeLlmAdapter(
            "openai", script=list(streams), structured=list(structured), window=window
        )

        def factory(
            provider: str, config: ModelConfig, recorder: Any, tracer: Any = None
        ) -> LlmGateway:
            assert adapter is not None
            return LlmGateway(provider, adapter, model_config=config, recorder=recorder)

        events: list[TurnEvent] = []
        stream = runner.run_turn(
            self.sessionmaker,
            gateway_factory=factory,
            provider="openai",
            model_config=self.model_config,
            begun=begun,
        )
        async with aclosing(stream) as turn_events:
            async for event in turn_events:
                events.append(event)
        turned = Turned(begun.turn.id, events, adapter)
        if turned.types[-1] == "turn_completed":
            self.committed.append(("candidate", await self._candidate_text(begun.turn.id)))
            deltas = [e.data.text for e in events if e.type == "message_delta"]
            self.committed.append(("assistant", "".join(deltas)))
        return turned

    async def turn(
        self,
        content: str,
        structured: Sequence[FakeStructured | LlmError],
        *,
        window: ModelWindow = FAKE_MODEL_WINDOW,
        answer: str = "What would you do next?",
    ) -> Turned:
        begun = await self.begin(content)
        return await self.run(begun, structured, [reply(answer)], window=window)

    async def _candidate_text(self, turn_id: uuid.UUID) -> str:
        async with self.sessionmaker() as db:
            return (
                await db.execute(
                    select(Message.content).where(
                        Message.turn_id == turn_id, Message.role == "candidate"
                    )
                )
            ).scalar_one()

    async def candidate_id(self, turn_id: uuid.UUID) -> uuid.UUID:
        async with self.sessionmaker() as db:
            return (
                await db.execute(
                    select(Message.id).where(
                        Message.turn_id == turn_id, Message.role == "candidate"
                    )
                )
            ).scalar_one()


async def new_driver(sessionmaker: Maker, settings: Settings, catalog: ScenarioCatalog) -> Driver:
    row = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        scenario_id=SCENARIO_ID,
        provider="openai",
    )
    config = await service.load_llm_config(sessionmaker, row.id)
    return Driver(sessionmaker, row.id, config.model_config)


async def calls_of(sessionmaker: Maker, turn_id: uuid.UUID) -> list[LlmCall]:
    async with sessionmaker() as db:
        rows = await db.execute(
            select(LlmCall).where(LlmCall.turn_id == turn_id).order_by(LlmCall.started_at)
        )
        return list(rows.scalars())


async def summary_rows(sessionmaker: Maker, session_id: uuid.UUID) -> list[PhaseSummaryRow]:
    async with sessionmaker() as db:
        rows = await db.execute(
            select(PhaseSummaryRow).where(PhaseSummaryRow.session_id == session_id)
        )
        return list(rows.scalars())


async def session_row(sessionmaker: Maker, session_id: uuid.UUID) -> InterviewSession:
    async with sessionmaker() as db:
        return (
            await db.execute(select(InterviewSession).where(InterviewSession.id == session_id))
        ).scalar_one()


async def turn_row(sessionmaker: Maker, turn_id: uuid.UUID) -> Turn:
    async with sessionmaker() as db:
        return (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one()


async def turn_messages(sessionmaker: Maker, turn_id: uuid.UUID) -> list[str]:
    async with sessionmaker() as db:
        rows = await db.execute(select(Message.role).where(Message.turn_id == turn_id))
        return sorted(rows.scalars())


def text_of(request: LlmRequest) -> str:
    return "\n".join(message.content for message in request.messages)


def window_for_decision_budget(budget: int) -> ModelWindow:
    """A model window whose D8 openai decision budget is exactly ``budget``.

    ``R`` and ``m`` come from ``app.context.limits`` (REA-127), so a margin or
    reserve change cannot leave this helper stale: the assertion checks it.
    """
    keep = 100 - SAFETY_MARGIN_PERCENT["openai"]
    window = ModelWindow(
        max_input_tokens=-(-budget * 100 // keep) + TASK_MAX_OUTPUT_TOKENS["decision"],
        max_output_tokens=16_384,
    )
    computed = compute_budget(
        task="decision", provider="openai", window=window, configured_max_input_tokens=None
    )
    assert computed.input_budget == budget
    return window


def checklist_item(catalog: ScenarioCatalog, phase: Phase) -> str:
    scenario = catalog.get(SCENARIO_ID)
    assert scenario is not None
    phases = scenario.meta.phases
    return phases.for_phase(content_phase(phase)).checklist[0].id


async def advance_to(driver: Driver, target: Phase) -> dict[Phase, list[uuid.UUID]]:
    """Two turns per phase (an answer, then a move-on) up to ``target``; each new
    phase's first turn makes its predecessor's summary. Returns the candidate
    message ids of each completed phase."""
    candidates: dict[Phase, list[uuid.UUID]] = {}
    for index, phase in enumerate(PHASES[: PHASES.index(target)]):
        first: list[FakeStructured | LlmError] = [decision()]
        if index > 0:
            previous = PHASES[index - 1]
            first = [summary(previous, candidates[previous][:1]), decision()]
        answered = await driver.turn(f"An answer in {phase.value}.", first)
        assert answered.types[-1] == "turn_completed", answered.last
        moved = await driver.turn(f"Let us move on from {phase.value}.", [move_on()])
        assert moved.types[-1] == "turn_completed", moved.last
        candidates[phase] = [
            await driver.candidate_id(answered.turn_id),
            await driver.candidate_id(moved.turn_id),
        ]
    return candidates


# --- AC1-AC4, AC10: a long session -------------------------------------------------------


async def test_a_long_session_summarizes_elides_keeps_facts_and_records_every_call(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    driver = await new_driver(sessionmaker, test_settings, catalog)
    turns: list[Turned] = []
    expected_tasks: list[list[str]] = []
    candidates: dict[Phase, list[uuid.UUID]] = {}

    # Five phases: an answer, then a move-on. Each new phase's first turn makes
    # the summary of the phase before it, with one seeded fact.
    for index, phase in enumerate(PHASES[:-1]):
        first: list[FakeStructured | LlmError] = [decision()]
        tasks = ["decision", "response"]
        if index > 0:
            previous = PHASES[index - 1]
            first = [summary(previous, candidates[previous][:1], usage=USAGE), decision()]
            tasks = ["summary", "decision", "response"]
        answered = await driver.turn(f"My answer in {phase.value}.", first)
        moved = await driver.turn(f"Let us move on from {phase.value}.", [move_on()])
        turns += [answered, moved]
        expected_tasks += [tasks, ["decision", "response"]]
        candidates[phase] = [
            await driver.candidate_id(answered.turn_id),
            await driver.candidate_id(moved.turn_id),
        ]

    # The last move-on: its reply opens the last phase (M03 A15).
    opener = turns[-1]

    # The last phase, trade-offs: one long message, then short ones.
    last = PHASES[-1]
    long_text = "A long trade-off discussion. " * 270  # 7,830 characters: about 1,960 fake tokens
    t1 = await driver.turn(
        long_text, [summary(PHASES[-2], candidates[PHASES[-2]][:1], usage=USAGE), decision()]
    )
    turns.append(t1)
    expected_tasks.append(["summary", "decision", "response"])
    for n in range(2, 5):
        turns.append(await driver.turn(f"Short point {n}.", [decision()]))
        expected_tasks.append(["decision", "response"])

    # Turn 5 has ten current-phase messages: the reply that opened the phase
    # (M03 A15) and nine messages of its own turns. Its budget fits everything but the
    # long first message, so P2 elision replaces the two messages before the
    # last eight: the opening reply and the long message. Its decision cites
    # the elided message and its own as coverage evidence.
    previous_meta = (await calls_of(sessionmaker, turns[-1].turn_id))[0].context_meta
    assert previous_meta is not None
    budget = previous_meta["estimated_input_tokens"] - 1000
    begun = await driver.begin("Short point 5.")
    elided_id = await driver.candidate_id(t1.turn_id)
    opening_id = await assistant_message_id(sessionmaker, opener.turn_id)
    visible_id = await driver.candidate_id(begun.turn.id)
    citing = decision(
        coverage_updates=[
            {
                "item_id": checklist_item(catalog, last),
                "status": "partial",
                "evidence_message_ids": [str(elided_id), str(visible_id)],
            }
        ]
    )
    t5 = await driver.run(begun, [citing], [reply()], window=window_for_decision_budget(budget))
    turns.append(t5)
    expected_tasks.append(["decision", "response"])

    final = await driver.turn("I am done.", [move_on()])
    turns.append(final)
    expected_tasks.append(["decision", "response"])

    # AC1: every turn completed, one summary per completed phase, the session is over.
    assert all(t.types[-1] == "turn_completed" for t in turns), [t.last for t in turns]
    rows = await summary_rows(sessionmaker, driver.session_id)
    assert sorted(row.phase for row in rows) == sorted(p.value for p in PHASES[:-1])
    assert (await session_row(sessionmaker, driver.session_id)).current_phase == "completed"

    # AC1, AC10: P2 elision happened on turn 5, of exactly the opening reply and
    # the long first message.
    decision_call = (await calls_of(sessionmaker, t5.turn_id))[0]
    meta = decision_call.context_meta
    assert meta is not None and decision_call.task == "decision"
    actions = {item["item_id"]: item["action"] for item in meta["items"]}
    assert actions[str(opening_id)] == "elided"
    assert actions[str(elided_id)] == "elided"
    assert actions[str(visible_id)] == "kept"
    assert actions["elided_messages"] == "kept"
    assert long_text not in text_of(t5.requests("decision")[0])
    assert "[2 earlier messages elided]" in text_of(t5.requests("decision")[0])
    # A5: the elided id is not evidence; the visible one is.
    async with sessionmaker() as db:
        record = (await db.execute(select(Turn.decision).where(Turn.id == t5.turn_id))).scalar_one()
    approved = record["approved"]["coverage_updates"]
    assert [u["evidence_message_ids"] for u in approved] == [[str(visible_id)]]
    assert {"rule": "invalid_evidence", "original": str(elided_id), "applied": None} in record[
        "adjustments"
    ]

    # AC2: every seeded fact of a prior phase is in the final turn's decision pack.
    final_decision = text_of(final.requests("decision")[0])
    for phase in PHASES[:-1]:
        assert seed_fact(phase) in final_decision, phase
        assert f"SUMMARY-{phase.value}" in final_decision, phase

    # AC3: the original transcript is complete and unchanged.
    async with sessionmaker() as db:
        stored = await db.execute(
            select(Message.role, Message.content)
            .join(Turn, Message.turn_id == Turn.id)
            .where(Message.session_id == driver.session_id)
            .order_by(Turn.seq, Message.role.desc())
        )
        assert [(role, content) for role, content in stored] == driver.committed
    assert len(driver.committed) == 2 * len(turns)

    # AC4: one row per call, in the expected order, correlated and described.
    for turned, tasks in zip(turns, expected_tasks, strict=True):
        calls = await calls_of(sessionmaker, turned.turn_id)
        assert [c.task for c in calls] == tasks, turned.turn_id
        # No new event type: the summary call reports usage like the others.
        assert turned.types.count("usage_updated") == len(calls), turned.turn_id
        for call in calls:
            assert call.session_id == driver.session_id
            assert call.turn_id == turned.turn_id
            assert call.status == "succeeded"
            assert call.context_meta is not None, call.task
            assert call.context_meta["policy_version"].startswith(call.task)
            assert call.prompt_id == call.task
            assert call.prompt_version.startswith(f"{call.task}@")
            assert call.prompt_sha256 is not None and len(call.prompt_sha256) == 64
            # D13: the estimate against the reported input tokens.
            estimated = call.context_meta["estimated_input_tokens"]
            assert call.context_meta["estimate_error_ratio"] == pytest.approx(estimated / 500)


# --- REA-125: the opening question of a new phase -------------------------------------------


async def assistant_message_id(sessionmaker: Maker, turn_id: uuid.UUID) -> uuid.UUID:
    async with sessionmaker() as db:
        return (
            await db.execute(
                select(Message.id).where(Message.turn_id == turn_id, Message.role == "assistant")
            )
        ).scalar_one()


async def test_the_first_turn_of_a_new_phase_sees_the_opening_question(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    """M03 A15: the advancing turn's reply opens the next phase, so that phase's
    decision and response packs hold it; its stored tag and the old phase's
    summary input stay as they were."""
    driver = await new_driver(sessionmaker, test_settings, catalog)
    first, second = PHASES[0], PHASES[1]
    opening = "OPENING-QUESTION: which features must the service have?"

    answered = await driver.turn(f"An answer in {first.value}.", [decision()])
    moved = await driver.turn("Let us move on.", [move_on()], answer=opening)
    assert moved.types[-1] == "turn_completed", moved.last
    answer_id = await driver.candidate_id(answered.turn_id)
    opening_id = await assistant_message_id(sessionmaker, moved.turn_id)

    begun = await driver.begin("It must shorten links and redirect.")
    citing = decision(
        coverage_updates=[
            {
                "item_id": checklist_item(catalog, second),
                "status": "partial",
                "evidence_message_ids": [str(opening_id), str(begun.candidate.id)],
            }
        ]
    )
    turned = await driver.run(begun, [summary(first, [answer_id]), citing], [reply()])
    assert turned.types[-1] == "turn_completed", turned.last

    # The opening question is in both packs, as an interviewer message right
    # before the candidate's answer.
    for task in ("decision", "response"):
        [request] = turned.requests(task)
        roles = [(m.role, m.content) for m in request.messages]
        at = roles.index(("assistant", opening))
        assert roles[at + 1][0] == "user", task
        assert str(begun.candidate.id) in roles[at + 1][1], task
    [decision_call, response_call] = [
        c for c in await calls_of(sessionmaker, begun.turn.id) if c.task != "summary"
    ]
    for call in (decision_call, response_call):
        assert call.context_meta is not None
        items = {item["item_id"]: item for item in call.context_meta["items"]}
        assert items[str(opening_id)]["action"] == "kept", call.task
        # REA-80: the decision policy gained ``available_constraints``.
        expected = {"decision": "decision-context@5", "response": "response-context@4"}
        assert call.context_meta["policy_version"] == expected[call.task]

    # A5 unchanged: the opening question is in the pack but is no evidence.
    async with sessionmaker() as db:
        record = (
            await db.execute(select(Turn.decision).where(Turn.id == begun.turn.id))
        ).scalar_one()
    approved = record["approved"]["coverage_updates"]
    assert [u["evidence_message_ids"] for u in approved] == [[str(begun.candidate.id)]]
    assert {"rule": "invalid_evidence", "original": str(opening_id), "applied": None} in record[
        "adjustments"
    ]

    # The stored transcript and the tag are unchanged.
    moved_turn = await turn_row(sessionmaker, moved.turn_id)
    assert moved_turn.phase_at_start == first.value
    async with sessionmaker() as db:
        content = (
            await db.execute(select(Message.content).where(Message.id == opening_id))
        ).scalar_one()
    assert content == opening
    assert (await session_row(sessionmaker, driver.session_id)).current_phase == second.value

    # A4 unchanged: the old phase's summary input still ends with the reply.
    [row] = await summary_rows(sessionmaker, driver.session_id)
    assert (row.phase, row.source_last_message_id) == (first.value, opening_id)
    [summary_request] = turned.requests("summary")
    assert opening in text_of(summary_request)


# --- AC5: a failed summary, and its retry -------------------------------------------------


async def test_a_failed_summary_fails_the_turn_and_the_retry_makes_one_summary(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    driver = await new_driver(sessionmaker, test_settings, catalog)
    candidates = await advance_to(driver, Phase.REQUIREMENTS_CLARIFICATION)
    before = (await session_row(sessionmaker, driver.session_id)).state_version

    begun = await driver.begin("The users are marketers.")
    failed = await driver.run(begun, [LlmError("down", code="provider_unavailable")], [reply()])

    assert failed.types == ["turn_started", "usage_updated", "error"]
    error = failed.last
    assert (error.data.code, error.data.retryable) == ("phase_summary_failed", True)  # type: ignore[union-attr]
    assert failed.requests("decision") == []  # no decision call after the summary failed
    assert await summary_rows(sessionmaker, driver.session_id) == []
    assert await turn_messages(sessionmaker, begun.turn.id) == ["candidate"]  # input kept
    assert (await turn_row(sessionmaker, begun.turn.id)).error_code == "phase_summary_failed"
    assert (await session_row(sessionmaker, driver.session_id)).state_version == before
    [failed_call] = await calls_of(sessionmaker, begun.turn.id)
    # A6: the original gateway code stays in ``llm_calls``.
    assert (failed_call.task, failed_call.error_code) == ("summary", "provider_unavailable")

    retried = await driver.run(
        await driver.retry(begun.turn.id),
        [summary(PHASES[0], candidates[PHASES[0]][:1]), decision()],
        [reply()],
    )
    assert retried.types[-1] == "turn_completed"
    assert len(await summary_rows(sessionmaker, driver.session_id)) == 1
    calls = await calls_of(sessionmaker, begun.turn.id)
    assert [(c.task, c.status) for c in calls] == [
        ("summary", "failed"),
        ("summary", "succeeded"),
        ("decision", "succeeded"),
        ("response", "succeeded"),
    ]


async def test_a_retry_after_a_later_failure_reuses_the_stored_summary(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    driver = await new_driver(sessionmaker, test_settings, catalog)
    candidates = await advance_to(driver, Phase.REQUIREMENTS_CLARIFICATION)

    begun = await driver.begin("The users are marketers.")
    failed = await driver.run(
        begun,
        [summary(PHASES[0], candidates[PHASES[0]][:1]), FakeStructured("{not json")],
        [reply()],
    )
    assert failed.last.data.code == "decision_invalid"  # type: ignore[union-attr]
    assert len(await summary_rows(sessionmaker, driver.session_id)) == 1

    retried = await driver.run(await driver.retry(begun.turn.id), [decision()], [reply()])
    assert retried.types[-1] == "turn_completed"
    assert retried.requests("summary") == []
    assert len(await summary_rows(sessionmaker, driver.session_id)) == 1


# --- AC6: an essential context that cannot fit ---------------------------------------------


async def test_an_oversized_essential_context_fails_with_context_budget_exceeded(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    driver = await new_driver(sessionmaker, test_settings, catalog)
    before = await session_row(sessionmaker, driver.session_id)

    begun = await driver.begin("It shortens links.")
    turned = await driver.run(
        begun, [decision()], [reply()], window=window_for_decision_budget(500)
    )

    assert turned.types == ["turn_started", "decision_started", "error"]
    error = turned.last
    assert (error.data.code, error.data.retryable) == ("context_budget_exceeded", False)  # type: ignore[union-attr]
    # A16 (REA-127): no "shorten your message"; earlier-phase data is usually the cause.
    assert error.data.user_action == "none"  # type: ignore[union-attr]
    assert turned.adapter.structured_requests == ()  # refused before any call
    assert await calls_of(sessionmaker, begun.turn.id) == []
    assert await turn_messages(sessionmaker, begun.turn.id) == ["candidate"]
    after = await session_row(sessionmaker, driver.session_id)
    assert (after.state_version, after.current_phase, after.domain_state) == (
        before.state_version,
        before.current_phase,
        before.domain_state,
    )


# --- AC7: cancelled during the summary call -------------------------------------------------


async def test_cancelling_during_the_summary_call_stores_no_summary_and_no_turn_state(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    driver = await new_driver(sessionmaker, test_settings, catalog)
    candidates = await advance_to(driver, Phase.REQUIREMENTS_CLARIFICATION)
    before = await session_row(sessionmaker, driver.session_id)

    begun = await driver.begin("The users are marketers.")
    answer = summary(PHASES[0], candidates[PHASES[0]][:1])
    slow = FakeLlmAdapter(
        "openai",
        script=[reply()],
        structured=[FakeStructured(answer.content, pause=30), decision()],
    )
    run = asyncio.create_task(driver.run(begun, [], adapter=slow))
    for _ in range(200):
        if slow.structured_requests:
            break
        await asyncio.sleep(0.02)
    [(in_flight, _)] = slow.structured_requests
    assert in_flight.task == "summary"
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    turn = await turn_row(sessionmaker, begun.turn.id)
    for _ in range(100):
        if turn.status != "running":
            break
        await asyncio.sleep(0.02)
        turn = await turn_row(sessionmaker, begun.turn.id)
    assert turn.status == "cancelled"
    assert await summary_rows(sessionmaker, driver.session_id) == []
    assert await turn_messages(sessionmaker, begun.turn.id) == ["candidate"]
    after = await session_row(sessionmaker, driver.session_id)
    assert (after.state_version, after.current_phase) == (
        before.state_version,
        before.current_phase,
    )
    calls: list[LlmCall] = []
    for _ in range(100):
        calls = await calls_of(sessionmaker, begun.turn.id)
        if calls:
            break
        await asyncio.sleep(0.02)
    assert [(c.task, c.status) for c in calls] == [("summary", "cancelled")]


# --- AC8: no data of another session -------------------------------------------------------


async def test_a_new_session_never_receives_an_earlier_sessions_data(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    earlier = await new_driver(sessionmaker, test_settings, catalog)
    marker = "ALPHA-MARKER-1f9c"
    a1 = await earlier.turn(f"{marker} in the introduction.", [decision()])
    a2 = await earlier.turn(f"{marker} again; move on.", [move_on()])
    a_ids = [await earlier.candidate_id(a1.turn_id), await earlier.candidate_id(a2.turn_id)]
    alpha_summary = FakeStructured(
        json.dumps(
            {
                "schema_version": 1,
                "summary_text": f"{marker} summary.",
                "facts": [
                    {
                        "kind": "constraint",
                        "statement": f"{marker} fact.",
                        "value": None,
                        "evidence_message_ids": [str(a_ids[0])],
                    }
                ],
            }
        )
    )
    a3 = await earlier.turn("Requirements now.", [alpha_summary, decision()])
    assert a3.types[-1] == "turn_completed"

    later = await new_driver(sessionmaker, test_settings, catalog)
    b_turns = [await later.turn("Hello.", [decision()])]
    b_turns.append(await later.turn("Move on.", [move_on()]))
    b_first = await later.candidate_id(b_turns[0].turn_id)
    b_turns.append(await later.turn("Requirements.", [summary(PHASES[0], [b_first]), decision()]))
    assert all(t.types[-1] == "turn_completed" for t in b_turns)

    requests = [
        r
        for t in b_turns
        for r in (*[q for q, _ in t.adapter.structured_requests], *t.adapter.requests)
    ]
    assert {r.task for r in requests} == {"summary", "decision", "response"}
    for request in requests:
        text = text_of(request)
        assert marker not in text
        assert all(str(i) not in text for i in a_ids)
        assert request.correlation.session_id == later.session_id
    [b_summary] = await summary_rows(sessionmaker, later.session_id)
    assert marker not in json.dumps(b_summary.content)


# --- AC11: a refused summary ---------------------------------------------------------------


async def test_a_refused_summary_ends_the_turn_with_decision_refused_not_retryable(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    driver = await new_driver(sessionmaker, test_settings, catalog)
    await advance_to(driver, Phase.REQUIREMENTS_CLARIFICATION)

    begun = await driver.begin("The users are marketers.")
    turned = await driver.run(begun, [FakeStructured("{}", refused=True)], [reply()])

    error = turned.last
    assert error.type == "error"
    assert (error.data.code, error.data.retryable) == ("decision_refused", False)  # type: ignore[union-attr]
    assert await summary_rows(sessionmaker, driver.session_id) == []
    assert await turn_messages(sessionmaker, begun.turn.id) == ["candidate"]


# --- The summary call's context record --------------------------------------------------------


async def test_a_summary_call_without_reported_usage_has_no_error_ratio(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    """D13: unknown usage gives a null ratio, never zero."""
    driver = await new_driver(sessionmaker, test_settings, catalog)
    candidates = await advance_to(driver, Phase.REQUIREMENTS_CLARIFICATION)
    turned = await driver.turn(
        "The users are marketers.", [summary(PHASES[0], candidates[PHASES[0]][:1]), decision()]
    )
    assert turned.types[-1] == "turn_completed"
    summary_call = (await calls_of(sessionmaker, turned.turn_id))[0]
    assert summary_call.task == "summary" and summary_call.input_tokens is None
    meta = summary_call.context_meta
    assert meta is not None
    assert meta["policy_version"] == "summary-context@1"
    assert meta["estimated_input_tokens"] > 0
    assert meta["estimate_error_ratio"] is None
    assert meta["estimator"] == "fake"
