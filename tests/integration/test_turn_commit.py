"""The atomic turn commit, CAS concurrency, cancel/retry and post-commit events
(M02 D6, D7, D11, D12; REA-23), keyless.

Real PostgreSQL, the fake adapter, the real turn graph and HTTP routes.

What the commit must guarantee: a turn's assistant message, its decision record
and every state effect (coverage, hint count, phase counter, phase transition,
completion) land in **one** transaction, and only when every node succeeded.
A failure anywhere, a cancellation or a lost compare-and-set leaves the session
exactly as it was, except for the candidate message and the ``llm_calls`` rows,
which are kept for the retry and for usage.
"""

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.config import Settings
from app.factory import create_app
from app.interview import lifecycle, service, turn_commit
from app.interview.domain.decision import DECISION_SCHEMA_VERSION, InterviewDecision
from app.interview.models import InterviewSession, Message, PhaseTransition, Turn
from app.interview.workflow import turn_graph
from app.llm.contracts import TextDelta
from app.llm.errors import AdapterError
from app.llm.fake import FakePause, FakeStream, FakeStructured
from app.observability.models import LlmCall
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.test_decision_first_api import USAGE, Adapters, adapter
from tests.integration.test_turns_api import (
    MUTATION,
    Maker,
    Sse,
    _stream_then_disconnect,
    _wait_until_not_running,
    assert_well_ordered,
    new_session,
    parse_sse,
    post_retry,
    post_turn,
)


def decision(**fields: Any) -> InterviewDecision:
    values: dict[str, Any] = {
        "intent": "answer",
        "proposed_action": "ask_question",
        "coverage_updates": [],
        "focus_item_id": None,
        "hint_level": 0,
        "assessment_note": "Private note.",
        "response_brief": "Ask the next question.",
    }
    values.update(fields)
    return InterviewDecision.model_validate(values)


# The candidate asks to move on: an approved advance with one unmet required item.
MOVE_ON = decision(intent="move_on_request", proposed_action="advance_phase")
PARTIAL_RESTATE = decision(
    coverage_updates=[
        {"item_id": "restates-the-problem", "status": "partial", "evidence_message_ids": []}
    ]
)


@dataclass(frozen=True)
class SessionState:
    """Everything a turn may change, read back for before/after comparisons."""

    status: str
    current_phase: str
    phase_turn_count: int
    phase_active_ms: int
    phase_started_at: datetime
    active_since: datetime | None
    completion_kind: str | None
    completed_at: datetime | None
    domain_state: dict[str, Any]
    state_version: int
    transitions: int


async def session_state(sessionmaker: Maker, session_id: uuid.UUID) -> SessionState:
    async with sessionmaker() as db:
        row = (
            await db.execute(select(InterviewSession).where(InterviewSession.id == session_id))
        ).scalar_one()
        transitions = (
            await db.execute(
                select(func.count())
                .select_from(PhaseTransition)
                .where(PhaseTransition.session_id == session_id)
            )
        ).scalar_one()
    return SessionState(
        status=row.status,
        current_phase=row.current_phase,
        phase_turn_count=row.phase_turn_count,
        phase_active_ms=row.phase_active_ms,
        phase_started_at=row.phase_started_at,
        active_since=row.active_since,
        completion_kind=row.completion_kind,
        completed_at=row.completed_at,
        domain_state=row.domain_state,
        state_version=row.state_version,
        transitions=transitions,
    )


async def roles(sessionmaker: Maker, session_id: uuid.UUID) -> list[str]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(Message.role)
            .where(Message.session_id == session_id)
            .order_by(Message.created_at)
        )
        return list(result.scalars())


async def llm_tasks(sessionmaker: Maker, session_id: uuid.UUID) -> list[str]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(LlmCall.task)
            .where(LlmCall.session_id == session_id)
            .order_by(LlmCall.started_at)
        )
        return list(result.scalars())


async def transitions(sessionmaker: Maker, session_id: uuid.UUID) -> list[PhaseTransition]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(PhaseTransition)
            .where(PhaseTransition.session_id == session_id)
            .order_by(PhaseTransition.created_at)
        )
        return list(result.scalars())


async def only_turn(sessionmaker: Maker, session_id: uuid.UUID) -> Turn:
    async with sessionmaker() as db:
        return (await db.execute(select(Turn).where(Turn.session_id == session_id))).scalar_one()


async def set_session(sessionmaker: Maker, session_id: uuid.UUID, **values: Any) -> None:
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession).where(InterviewSession.id == session_id).values(**values)
        )


def types(events: list[Sse]) -> list[str]:
    return [e.event for e in events]


def app_for(test_settings: Settings, adapters: Adapters) -> Any:
    return create_app(fake_mode(test_settings), gateway_factory=adapters)


# --- A successful commit ------------------------------------------------------------------


async def test_a_turn_without_a_phase_change_commits_its_state_and_decision(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    adapters = Adapters([adapter(FakeStructured.of(PARTIAL_RESTATE, usage=USAGE))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        before = await session_state(sessionmaker, session_id)
        events = parse_sse((await post_turn(client, session_id, "A short link service.")).text)

    assert_well_ordered(events)
    assert types(events)[-2:] == ["session_state", "turn_completed"]
    assert "phase_changed" not in types(events)

    after = await session_state(sessionmaker, session_id)
    assert after.state_version == before.state_version + 1
    assert after.phase_turn_count == 1
    assert after.current_phase == "problem_introduction" and after.transitions == 0
    assert after.domain_state["coverage"] == {
        "problem_introduction": {"restates-the-problem": "partial"}
    }
    # The phase clock does not restart without a phase change.
    assert (after.phase_started_at, after.active_since) == (
        before.phase_started_at,
        before.active_since,
    )

    completed = events[-1].payload["data"]
    assert completed["state_version"] == after.state_version
    state = events[-2].payload["data"]
    assert (state["current_phase"], state["phase_turn_count"], state["state_version"]) == (
        "problem_introduction",
        1,
        after.state_version,
    )

    turn = await only_turn(sessionmaker, session_id)
    assert (turn.status, turn.decision_schema_version) == ("completed", DECISION_SCHEMA_VERSION)
    assert turn.decision is not None
    assert set(turn.decision) == {"decision", "approved", "adjustments"}
    assert turn.decision["decision"]["assessment_note"] == "Private note."
    assert turn.decision["approved"]["action"] == "ask_question"
    # met without evidence would be downgraded; partial needs none, so no adjustment.
    assert turn.decision["adjustments"] == []
    # The stored decision is never streamed.
    assert "Private note." not in " ".join(str(e.payload) for e in events)


async def test_a_move_on_request_advances_and_records_the_unmet_items(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    adapters = Adapters([adapter(FakeStructured.of(MOVE_ON))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        before = await session_state(sessionmaker, session_id)
        events = parse_sse((await post_turn(client, session_id, "Let's move on.")).text)

    assert_well_ordered(events)
    assert types(events)[-3:] == ["phase_changed", "session_state", "turn_completed"]
    assert events[-3].payload["data"] == {
        "from": "problem_introduction",
        "to": "requirements_clarification",
        "exit_reason": "candidate_request",
        "unmet_count": 1,
    }
    state = events[-2].payload["data"]
    assert state["current_phase"] == "requirements_clarification"
    assert state["phases"][0] == {
        "id": "problem_introduction",
        "state": "done",
        "exit_reason": "candidate_request",
    }

    after = await session_state(sessionmaker, session_id)
    assert (after.current_phase, after.phase_turn_count, after.phase_active_ms) == (
        "requirements_clarification",
        0,
        0,
    )
    assert after.state_version == before.state_version + 1
    # The new phase's clock starts at the commit.
    assert after.phase_started_at > before.phase_started_at
    assert after.active_since == after.phase_started_at
    (transition,) = await transitions(sessionmaker, session_id)
    turn = await only_turn(sessionmaker, session_id)
    assert (
        transition.turn_id,
        transition.from_phase,
        transition.to_phase,
        transition.exit_reason,
        transition.unmet_item_ids,
        transition.coverage_snapshot,
    ) == (
        turn.id,
        "problem_introduction",
        "requirements_clarification",
        "candidate_request",
        ["restates-the-problem"],
        {},
    )


async def test_a_turn_limit_exit_records_the_unmet_items(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """D4/D5: max_turns 3 for problem_introduction; the third turn is the last."""
    adapters = Adapters([adapter(FakeStructured.of(PARTIAL_RESTATE))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        await set_session(sessionmaker, session_id, phase_turn_count=2)
        events = parse_sse((await post_turn(client, session_id, "Still thinking.")).text)

    assert events[-3].payload["data"] == {
        "from": "problem_introduction",
        "to": "requirements_clarification",
        "exit_reason": "turn_limit",
        "unmet_count": 1,
    }
    (transition,) = await transitions(sessionmaker, session_id)
    assert (transition.exit_reason, transition.unmet_item_ids) == (
        "turn_limit",
        ["restates-the-problem"],
    )
    # The coverage at exit includes this turn's update.
    assert transition.coverage_snapshot == {"restates-the-problem": "partial"}
    after = await session_state(sessionmaker, session_id)
    assert (after.current_phase, after.phase_turn_count) == ("requirements_clarification", 0)


async def test_leaving_the_last_phase_completes_the_session_in_full(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """D2 and the REA-17 CHECK (approved 2026-12-02): a full completion stops the
    clock (``active_since = NULL``) and sets ``completed_at``."""
    adapters = Adapters([adapter(FakeStructured.of(MOVE_ON))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        await set_session(sessionmaker, session_id, current_phase="tradeoffs_wrapup")
        events = parse_sse((await post_turn(client, session_id, "I am done.")).text)
        refused = await post_turn(client, session_id, "One more thing.")

    assert events[-3].payload["data"]["to"] == "completed"
    state = events[-2].payload["data"]
    assert (state["status"], state["completion_kind"], state["current_phase"]) == (
        "completed",
        "full",
        "completed",
    )
    after = await session_state(sessionmaker, session_id)
    assert (after.status, after.completion_kind, after.current_phase) == (
        "completed",
        "full",
        "completed",
    )
    assert after.active_since is None and after.completed_at is not None
    assert (after.phase_turn_count, after.phase_active_ms) == (0, 0)
    (transition,) = await transitions(sessionmaker, session_id)
    assert (transition.from_phase, transition.to_phase) == ("tradeoffs_wrapup", "completed")

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "session_completed"


@pytest.mark.parametrize("phase", ["problem_introduction", "tradeoffs_wrapup"])
async def test_a_phase_change_stores_the_active_time_of_the_phase_it_ends(
    sessionmaker: Maker, test_settings: Settings, phase: str
) -> None:
    """REA-144: the transition row keeps the ended phase's active time, paused
    time excluded, also when the commit completes the session.

    The phase ran 60 s, was paused for 13.5 min and resumed 30 s before the turn.
    The API commits with the wall clock, so the upper bound allows for the turn
    itself; paused time would add 810 s.
    """
    adapters = Adapters([adapter(FakeStructured.of(MOVE_ON))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        await set_session(sessionmaker, session_id, current_phase=phase)
        now = datetime.now(UTC)
        await set_session(sessionmaker, session_id, active_since=now - timedelta(minutes=15))
        await lifecycle.pause(
            sessionmaker,
            session_id=session_id,
            expected_state_version=1,
            now=now - timedelta(minutes=14),
        )
        await lifecycle.resume(
            sessionmaker,
            session_id=session_id,
            expected_state_version=2,
            now=now - timedelta(seconds=30),
        )
        events = parse_sse((await post_turn(client, session_id, "Let's move on.")).text)

    assert "phase_changed" in types(events)
    (transition,) = await transitions(sessionmaker, session_id)
    assert transition.from_phase == phase
    assert transition.active_ms is not None
    assert 90_000 <= transition.active_ms < 150_000
    after = await session_state(sessionmaker, session_id)
    assert after.phase_active_ms == 0


async def test_an_approved_hint_is_counted(sessionmaker: Maker, test_settings: Settings) -> None:
    hint = decision(intent="hint_request", proposed_action="give_hint")
    adapters = Adapters([adapter(FakeStructured.of(hint))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        await set_session(sessionmaker, session_id, current_phase="requirements_clarification")
        await post_turn(client, session_id, "Can I get a hint?")

    after = await session_state(sessionmaker, session_id)
    assert after.domain_state["hints_used"] == {"requirements_clarification": 1}
    turn = await only_turn(sessionmaker, session_id)
    assert turn.decision is not None and turn.decision["approved"]["hint_id"] is not None


# --- Failure in each node commits nothing ----------------------------------------------------


async def _raise(*args: object, **kwargs: object) -> Any:
    raise RuntimeError("injected failure")


def _raise_sync(*args: object, **kwargs: object) -> Any:
    raise RuntimeError("injected failure")


@pytest.mark.parametrize(
    ("node", "expected_code", "expected_calls"),
    [
        ("assemble_context", "internal_error", []),
        ("decide", "decision_invalid", ["decision"]),
        ("guard", "internal_error", ["decision"]),
        ("respond", "stream_interrupted", ["decision", "response"]),
        ("commit", "internal_error", ["decision", "response"]),
    ],
)
async def test_a_failure_in_any_node_commits_no_state(
    node: str,
    expected_code: str,
    expected_calls: list[str],
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every node fails once on a turn that would otherwise advance the phase.
    Kept: the candidate message and the calls made. Not committed: the reply,
    the domain state, the counters, the transition and the version."""
    structured: Any = FakeStructured.of(MOVE_ON, usage=USAGE)
    streams = [FakeStream.ok("Moving on.", usage=USAGE)]
    if node == "assemble_context":
        monkeypatch.setattr(service, "load_turn_inputs", _raise)
    elif node == "decide":
        structured = FakeStructured("not json", usage=USAGE)
    elif node == "guard":
        monkeypatch.setattr(turn_graph, "guard", _raise_sync)
    elif node == "respond":
        streams = [
            FakeStream((TextDelta(text="Moving"), AdapterError("x", code="provider_unavailable")))
        ]
    else:
        # The last step inside the commit transaction, after every write: the
        # transaction must roll them all back.
        monkeypatch.setattr(turn_commit, "state_view", _raise)

    adapters = Adapters([adapter(structured, streams=streams)])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        before = await session_state(sessionmaker, session_id)
        events = parse_sse((await post_turn(client, session_id, "Let's move on.")).text)

    assert_well_ordered(events)
    assert events[-1].event == "error"
    assert events[-1].payload["data"]["code"] == expected_code
    assert "phase_changed" not in types(events) and "session_state" not in types(events)

    assert await session_state(sessionmaker, session_id) == before
    assert await roles(sessionmaker, session_id) == ["candidate"]
    assert await llm_tasks(sessionmaker, session_id) == expected_calls
    turn = await only_turn(sessionmaker, session_id)
    assert (turn.status, turn.error_code, turn.decision) == ("failed", expected_code, None)


async def test_a_disconnect_mid_stream_cancels_and_commits_no_state(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    slow = FakeStream((TextDelta(text="Moving"), FakePause(30), TextDelta(text=" on.")))
    adapters = Adapters([adapter(FakeStructured.of(MOVE_ON), streams=[slow])])
    app = app_for(test_settings, adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        before = await session_state(sessionmaker, session_id)
        received = await _stream_then_disconnect(
            app,
            f"/api/sessions/{session_id}/turns",
            {"client_turn_id": str(uuid.uuid4()), "content": "Let's move on."},
        )

    events = parse_sse(received.decode())
    assert "session_state" not in types(events) and "turn_completed" not in types(events)
    turn = await _wait_until_not_running(sessionmaker, events[0].payload["turn_id"])
    assert (turn.status, turn.error_code) == ("cancelled", "cancelled_by_client")
    assert await session_state(sessionmaker, session_id) == before
    assert await roles(sessionmaker, session_id) == ["candidate"]


# --- Retry ------------------------------------------------------------------------------------


async def test_retrying_a_failed_turn_commits_one_reply_and_one_state_effect(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    broken = FakeStream((TextDelta(text="Mov"), AdapterError("x", code="provider_unavailable")))
    adapters = Adapters(
        [
            adapter(FakeStructured.of(MOVE_ON), streams=[broken]),
            adapter(FakeStructured.of(MOVE_ON)),
        ]
    )
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        before = await session_state(sessionmaker, session_id)
        client_turn_id = uuid.uuid4()
        failed = parse_sse(
            (await post_turn(client, session_id, "Let's move on.", client_turn_id)).text
        )
        turn_id = failed[0].payload["turn_id"]
        retried = parse_sse((await post_retry(client, session_id, turn_id)).text)
        # The same client_turn_id again is the completed turn, not a new one.
        duplicate = await post_turn(client, session_id, "Let's move on.", client_turn_id)

    assert failed[-1].event == "error" and retried[-1].event == "turn_completed"
    assert retried[0].payload["data"]["attempt"] == 2
    assert types(retried)[-3:] == ["phase_changed", "session_state", "turn_completed"]
    assert await roles(sessionmaker, session_id) == ["candidate", "assistant"]
    after = await session_state(sessionmaker, session_id)
    assert after.state_version == before.state_version + 1
    assert after.transitions == 1 and after.current_phase == "requirements_clarification"
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "turn_already_completed"


async def test_retrying_a_completed_turn_is_refused(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    adapters = Adapters([adapter(FakeStructured.of(PARTIAL_RESTATE))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Hello.")).text)
        refused = await post_retry(client, session_id, events[0].payload["turn_id"])
    # REA-23: a completed turn is not retried; its reply already is the session's.
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "turn_already_completed"


# --- Concurrency (D7) -------------------------------------------------------------------------


async def test_two_concurrent_turn_posts_run_one_and_refuse_the_other(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    def slow() -> Any:
        stream = FakeStream((TextDelta(text="One"), FakePause(0.5), TextDelta(text=" reply.")))
        return adapter(FakeStructured.of(PARTIAL_RESTATE), streams=[stream])

    adapters = Adapters([slow(), slow()])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        responses = await asyncio.gather(
            post_turn(client, session_id, "First."), post_turn(client, session_id, "Second.")
        )

    assert sorted(r.status_code for r in responses) == [200, 409]
    (refused,) = [r for r in responses if r.status_code == 409]
    assert refused.json()["error"]["code"] == "turn_in_progress"
    assert await roles(sessionmaker, session_id) == ["candidate", "assistant"]
    assert (await session_state(sessionmaker, session_id)).phase_turn_count == 1


async def _pause_behind_the_turns_back(sessionmaker: Maker, session_id: uuid.UUID) -> None:
    """What ``lifecycle.pause`` writes. Through the API it is refused while a turn
    runs (D7, ``turn_in_progress``), so the test plays a concurrent writer that got
    past that check: the compare-and-set is the last line of defence (approved
    2026-12-02)."""
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session_id)
            .values(
                status="paused",
                active_since=None,
                state_version=InterviewSession.state_version + 1,
            )
        )


async def test_a_state_change_during_the_turn_fails_its_commit_with_state_conflict(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_commit = turn_commit.commit_turn

    async def commit_after_a_pause(maker: Maker, **kwargs: Any) -> Any:
        async with maker() as db:
            session_id = (
                await db.execute(select(Turn.session_id).where(Turn.id == kwargs["turn_id"]))
            ).scalar_one()
        await _pause_behind_the_turns_back(maker, session_id)
        return await real_commit(maker, **kwargs)

    monkeypatch.setattr(turn_commit, "commit_turn", commit_after_a_pause)
    adapters = Adapters([adapter(FakeStructured.of(MOVE_ON, usage=USAGE))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Let's move on.")).text)
        paused = await session_state(sessionmaker, session_id)
        retry = await post_retry(client, session_id, events[0].payload["turn_id"])

    assert_well_ordered(events)
    error = events[-1].payload["data"]
    assert (error["code"], error["retryable"], error["user_action"]) == (
        "state_conflict",
        True,
        "retry",
    )
    assert "phase_changed" not in types(events) and "session_state" not in types(events)
    turn = await only_turn(sessionmaker, session_id)
    assert (turn.status, turn.error_code) == ("failed", "state_conflict")
    # Only the concurrent writer's change is there; the turn added nothing.
    assert (paused.status, paused.current_phase, paused.transitions) == (
        "paused",
        "problem_introduction",
        0,
    )
    assert paused.phase_turn_count == 0 and paused.domain_state["coverage"] == {}
    assert await roles(sessionmaker, session_id) == ["candidate"]
    assert await llm_tasks(sessionmaker, session_id) == ["decision", "response"]
    # The retry now meets the paused session before anything runs.
    assert retry.status_code == 409 and retry.json()["error"]["code"] == "session_paused"


# --- Turn start refuses closed sessions (D12) ----------------------------------------------


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({"status": "paused", "active_since": None}, "session_paused"),
        (
            {
                "status": "completed",
                "current_phase": "completed",
                "completion_kind": "early_finish",
                "completed_at": func.now(),
                "active_since": None,
            },
            "session_completed",
        ),
    ],
    ids=["paused", "completed"],
)
async def test_turn_and_retry_are_refused_on_a_paused_or_completed_session(
    values: dict[str, Any], code: str, sessionmaker: Maker, test_settings: Settings
) -> None:
    broken = FakeStream((AdapterError("x", code="provider_unavailable"),))
    adapters = Adapters([adapter(FakeStructured.of(PARTIAL_RESTATE), streams=[broken])])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        failed = parse_sse((await post_turn(client, session_id, "Hello.")).text)
        await set_session(sessionmaker, session_id, **values)
        before = await session_state(sessionmaker, session_id)
        turn = await post_turn(client, session_id, "Again.")
        retry = await post_retry(client, session_id, failed[0].payload["turn_id"])

    for response in (turn, retry):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == code
    assert len(adapters.used) == 1, "no LLM call after the refusal"
    assert await roles(sessionmaker, session_id) == ["candidate"]
    assert await session_state(sessionmaker, session_id) == before


async def test_session_codes_come_before_the_m01_turn_codes(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """Spec §11: the session checks answer first; a duplicate client_turn_id on
    a paused session is ``session_paused``, not ``turn_retry_required``."""
    broken = FakeStream((AdapterError("x", code="provider_unavailable"),))
    adapters = Adapters([adapter(FakeStructured.of(PARTIAL_RESTATE), streams=[broken])])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        client_turn_id = uuid.uuid4()
        await post_turn(client, session_id, "Hello.", client_turn_id)
        await set_session(sessionmaker, session_id, status="paused", active_since=None)
        duplicate = await post_turn(client, session_id, "Hello.", client_turn_id)
    assert duplicate.json()["error"]["code"] == "session_paused"


async def test_lifecycle_after_a_committed_turn_uses_the_new_version(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """The ``state_version`` that ``turn_completed`` reports is the one the next
    lifecycle call must send."""
    adapters = Adapters([adapter(FakeStructured.of(PARTIAL_RESTATE))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Hello.")).text)
        version = events[-1].payload["data"]["state_version"]
        stale = await client.post(
            f"/api/sessions/{session_id}/pause",
            json={"expected_state_version": version - 1},
            headers=MUTATION,
        )
        paused = await client.post(
            f"/api/sessions/{session_id}/pause",
            json={"expected_state_version": version},
            headers=MUTATION,
        )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "state_conflict"
    assert paused.status_code == 200 and paused.json()["state_version"] == version + 1


# --- Post-commit events are sent after the commit is visible (D11) --------------------------


async def _stream_observing(
    app: Any, path: str, body: dict[str, str], on_event: Callable[[str], Awaitable[None]]
) -> bytes:
    """Drives the app as uvicorn does and awaits ``on_event(type)`` as each SSE
    event reaches the client, before the app may send anything else. The client
    never disconnects."""
    raw = json.dumps(body).encode()
    body_sent = False
    never = asyncio.Event()
    received = bytearray()
    seen_blocks = 0

    async def receive() -> dict[str, Any]:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await never.wait()
        return {"type": "http.disconnect"}  # pragma: no cover

    async def send(message: dict[str, Any]) -> None:
        nonlocal seen_blocks
        if message["type"] != "http.response.body":
            return
        received.extend(message.get("body", b""))
        blocks = received.decode().replace("\r\n", "\n").split("\n\n")[:-1]
        for block in blocks[seen_blocks:]:
            for line in block.split("\n"):
                if line.startswith("event: "):
                    await on_event(line.removeprefix("event: "))
        seen_blocks = len(blocks)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1:8000"),
            (b"origin", b"http://127.0.0.1:8000"),
            (b"x-app-request", b"1"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(raw)).encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
        "state": {},
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return bytes(received)


@dataclass(frozen=True)
class Visible:
    """What another connection sees in the database at one moment."""

    roles: list[str]
    state_version: int
    transitions: int
    turn_status: str


async def _visible(sessionmaker: Maker, session_id: uuid.UUID) -> Visible:
    state = await session_state(sessionmaker, session_id)
    turn = await only_turn(sessionmaker, session_id)
    return Visible(
        roles=await roles(sessionmaker, session_id),
        state_version=state.state_version,
        transitions=state.transitions,
        turn_status=turn.status,
    )


async def test_post_commit_events_reach_the_client_only_once_the_commit_is_visible(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """Review of REA-23: checking the order after the response ended cannot tell
    "sent after the commit" from "sent before a commit that then succeeded". Here
    the test looks at the database from its own connection at the moment each
    event reaches the client, while the server waits for the send to finish.

    Only the post-commit events promise anything about the commit. The graph
    runs in its own task and queues its events, so it may commit while earlier
    events (``usage_updated``, late ``message_delta``) are still on their way;
    D11 allows that. The pause after the first delta keeps the graph inside
    ``respond`` while that first delta is observed, so the test also shows it
    can see the state before the commit."""
    stream = FakeStream((TextDelta(text="Moving"), FakePause(0.5), TextDelta(text=" on.")))
    adapters = Adapters([adapter(FakeStructured.of(MOVE_ON), streams=[stream])])
    app = app_for(test_settings, adapters)
    seen: dict[str, Visible] = {}
    async with serve(app) as client:
        session_id = await new_session(client)
        before = await session_state(sessionmaker, session_id)

        async def look(event: str) -> None:
            if event in {"message_delta", "phase_changed", "session_state"}:
                seen.setdefault(event, await _visible(sessionmaker, session_id))

        received = await _stream_observing(
            app,
            f"/api/sessions/{session_id}/turns",
            {"client_turn_id": str(uuid.uuid4()), "content": "Let's move on."},
            look,
        )

    assert types(parse_sse(received.decode()))[-3:] == [
        "phase_changed",
        "session_state",
        "turn_completed",
    ]
    # The first delta, while the response still streams: nothing is committed yet.
    assert seen["message_delta"] == Visible(["candidate"], before.state_version, 0, "running")
    # When the post-commit events arrive, the commit is already visible elsewhere.
    committed = Visible(["candidate", "assistant"], before.state_version + 1, 1, "completed")
    assert seen["phase_changed"] == committed
    assert seen["session_state"] == committed
