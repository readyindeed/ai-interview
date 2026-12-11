"""Constraint staging, commit and rollback (M05 D9, D10, D11; REA-63), keyless.

Real PostgreSQL, the fake adapter, the real turn graph and HTTP routes.

**How a constraint gets staged here.** The live graph stages a constraint when
``add_constraint`` succeeds (REA-80). These tests start each graph run with
``StagedEffects`` already in its state (``_pre_stage``, a test-only wrapper
around ``TURN_GRAPH``; no production seam), which is exactly what the executor
leaves behind (approved 2026-12-09). ``test_tool_loop`` covers the same paths
with the real tool.

What D10 asks: the staged constraint is inserted into ``session_constraints`` in
the turn's commit transaction, or not at all. A failed, cancelled or
conflicting turn leaves the table unchanged; a retry starts from scratch.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select, update

from app.config import Settings
from app.content.loader import load_catalog
from app.interview import turn_commit
from app.interview.models import InterviewSession, SessionConstraint
from app.interview.service import InterviewError
from app.interview.tools.contracts import StagedEffects
from app.interview.turn_commit import CommittedTurn
from app.interview.workflow import turn_graph
from app.llm.contracts import TextDelta
from app.llm.errors import AdapterError
from app.llm.fake import FakePause, FakeStream, FakeStructured
from tests.conftest import serve
from tests.content_fixtures import RUBRIC_V1
from tests.integration.test_decision_first_api import USAGE, Adapters, adapter
from tests.integration.test_turn_commit import (
    app_for,
    decision,
    only_turn,
    roles,
    session_state,
    set_session,
    types,
)
from tests.integration.test_turns_api import (
    Maker,
    _stream_then_disconnect,
    _wait_until_not_running,
    assert_well_ordered,
    new_session,
    parse_sse,
    post_retry,
    post_turn,
)

OUTAGE = next(
    c
    for c in load_catalog().get("url-shortener").meta.constraints  # type: ignore[union-attr]
    if c.id == "regional-outage"
)
ASK = decision()


class _PreStaged:
    """``TURN_GRAPH`` with ``staged`` already in the input state of every run."""

    def __init__(self, graph: Any, staged: StagedEffects) -> None:
        self._graph = graph
        self._staged = staged

    def astream(self, graph_input: dict[str, Any], **kwargs: Any) -> AsyncIterator[Any]:
        stream: AsyncIterator[Any] = self._graph.astream(
            {**graph_input, "staged": self._staged}, **kwargs
        )
        return stream


def _pre_stage(monkeypatch: pytest.MonkeyPatch, *constraint_ids: str) -> None:
    staged = StagedEffects(constraint_ids=constraint_ids)
    monkeypatch.setattr(turn_graph, "TURN_GRAPH", _PreStaged(turn_graph.TURN_GRAPH, staged))


async def _deep_dive_session(client: Any, sessionmaker: Maker) -> uuid.UUID:
    """A new session moved to Deep Dive, the only phase with ``add_constraint``."""
    session_id = await new_session(client)
    await set_session(sessionmaker, session_id, current_phase="deep_dive")
    return session_id


async def constraint_rows(
    sessionmaker: Maker, session_id: uuid.UUID
) -> list[tuple[str, uuid.UUID, str]]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(
                SessionConstraint.constraint_id,
                SessionConstraint.activated_turn_id,
                SessionConstraint.phase,
            )
            .where(SessionConstraint.session_id == session_id)
            .order_by(SessionConstraint.created_at)
        )
        return [tuple(row) for row in result]  # type: ignore[misc]


def _texts(requests: Any) -> str:
    return "\n".join(message.content for request in requests for message in request.messages)


# --- A successful turn --------------------------------------------------------------------


async def test_a_successful_turn_commits_exactly_one_constraint_row(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pre_stage(monkeypatch, OUTAGE.id)
    adapters = Adapters([adapter(FakeStructured.of(ASK, usage=USAGE))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        events = parse_sse((await post_turn(client, session_id, "I use a cache.")).text)

    assert_well_ordered(events)
    assert events[-1].event == "turn_completed"
    turn = await only_turn(sessionmaker, session_id)
    assert await constraint_rows(sessionmaker, session_id) == [(OUTAGE.id, turn.id, "deep_dive")]


async def test_the_response_gets_the_staged_constraint_but_never_its_interviewer_note(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D9: the response introduces the constraint from its title and candidate
    text. The interviewer note is decision context only: the next turn's decision
    sees it among the active constraints, no response ever does."""
    first = adapter(FakeStructured.of(ASK, usage=USAGE))
    second = adapter(FakeStructured.of(ASK, usage=USAGE))
    async with serve(app_for(test_settings, Adapters([first, second]))) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        with monkeypatch.context() as patch:
            _pre_stage(patch, OUTAGE.id)
            staged_turn = parse_sse((await post_turn(client, session_id, "A cache.")).text)
        next_turn = parse_sse((await post_turn(client, session_id, "Replicas.")).text)
    assert staged_turn[-1].event == next_turn[-1].event == "turn_completed"

    staging_response = _texts(first.requests)
    assert OUTAGE.title in staging_response
    assert OUTAGE.candidate_text in staging_response
    # The decision that staged it ran before the constraint was active: its
    # active constraints were none. Since REA-80 it saw OUTAGE among the
    # constraints it could add.
    staging_decision = _texts(r for r, _ in first.structured_requests)
    active = staging_decision.split("## Active constraints", 1)[1].split("## Constraints you", 1)[0]
    assert OUTAGE.title not in active and "(none)" in active
    assert OUTAGE.title in staging_decision.split("## Constraints you can add", 1)[1]

    next_decision = _texts(r for r, _ in second.structured_requests)
    assert OUTAGE.title in next_decision and OUTAGE.interviewer_note in next_decision
    assert OUTAGE.candidate_text in next_decision
    # Active is not "to introduce": the next reply is not told to announce it again.
    assert OUTAGE.candidate_text not in _texts(second.requests)

    for response in (first, second):
        assert OUTAGE.interviewer_note not in _texts(response.requests)
    assert len(await constraint_rows(sessionmaker, session_id)) == 1


# --- Failure, cancellation, conflict ---------------------------------------------------------


@pytest.mark.parametrize("failure", ["decision", "response", "commit"])
async def test_a_failed_turn_leaves_session_constraints_unchanged(
    failure: str,
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D10: the staged constraint is discarded with the turn. ``commit`` fails on
    the last step inside the commit transaction, after the insert: the rollback
    must take the row with it."""
    _pre_stage(monkeypatch, OUTAGE.id)
    structured = FakeStructured.of(ASK, usage=USAGE)
    streams: list[Any] = [FakeStream.ok("Noted.", usage=USAGE)]
    if failure == "decision":
        structured = FakeStructured("not json", usage=USAGE)
    elif failure == "response":
        streams = [
            FakeStream((TextDelta(text="No"), AdapterError("x", code="provider_unavailable")))
        ]
    else:

        async def broken_view(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("boom")

        monkeypatch.setattr(turn_commit, "state_view", broken_view)

    adapters = Adapters([adapter(structured, streams=streams)])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        before = await session_state(sessionmaker, session_id)
        events = parse_sse((await post_turn(client, session_id, "I use a cache.")).text)

    assert events[-1].event == "error"
    assert (await only_turn(sessionmaker, session_id)).status == "failed"
    assert await constraint_rows(sessionmaker, session_id) == []
    assert await session_state(sessionmaker, session_id) == before
    assert await roles(sessionmaker, session_id) == ["candidate"]


async def test_a_cancelled_turn_leaves_session_constraints_unchanged(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pre_stage(monkeypatch, OUTAGE.id)
    slow = FakeStream((TextDelta(text="Imagine"), FakePause(30), TextDelta(text=" this.")))
    app = app_for(test_settings, Adapters([adapter(FakeStructured.of(ASK), streams=[slow])]))
    async with serve(app) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        received = await _stream_then_disconnect(
            app,
            f"/api/sessions/{session_id}/turns",
            {"client_turn_id": str(uuid.uuid4()), "content": "I use a cache."},
        )

    events = parse_sse(received.decode())
    assert "turn_completed" not in types(events)
    turn = await _wait_until_not_running(sessionmaker, events[0].payload["turn_id"])
    assert turn.status == "cancelled"
    assert await constraint_rows(sessionmaker, session_id) == []


async def test_a_retry_of_a_failed_turn_commits_the_constraint_once(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failed attempt staged it and wrote nothing; the retry, a fresh graph
    run, stages it again and commits it once, linked to the same turn."""
    _pre_stage(monkeypatch, OUTAGE.id)
    broken = FakeStream((TextDelta(text="No"), AdapterError("x", code="provider_unavailable")))
    adapters = Adapters(
        [adapter(FakeStructured.of(ASK), streams=[broken]), adapter(FakeStructured.of(ASK))]
    )
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        failed = parse_sse((await post_turn(client, session_id, "I use a cache.")).text)
        assert failed[-1].event == "error"
        assert await constraint_rows(sessionmaker, session_id) == []
        retried = parse_sse(
            (await post_retry(client, session_id, failed[0].payload["turn_id"])).text
        )

    assert retried[-1].event == "turn_completed"
    turn = await only_turn(sessionmaker, session_id)
    assert turn.attempt_count == 2
    assert await constraint_rows(sessionmaker, session_id) == [(OUTAGE.id, turn.id, "deep_dive")]


async def test_a_duplicate_activation_is_blocked_by_the_unique_index(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D10: the tool refuses an active constraint (``duplicate_constraint``), so
    only a bug or a race could stage it again. The unique index stops it at the
    commit, which fails the turn with ``state_conflict`` (retryable) and writes
    nothing."""
    _pre_stage(monkeypatch, OUTAGE.id)
    adapters = Adapters([adapter(FakeStructured.of(ASK)), adapter(FakeStructured.of(ASK))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        first = parse_sse((await post_turn(client, session_id, "A cache.")).text)
        before = await session_state(sessionmaker, session_id)
        second = parse_sse((await post_turn(client, session_id, "Replicas.")).text)

    assert first[-1].event == "turn_completed"
    assert_well_ordered(second)
    error = second[-1].payload["data"]
    assert (error["code"], error["retryable"]) == ("state_conflict", True)
    assert len(await constraint_rows(sessionmaker, session_id)) == 1
    assert await session_state(sessionmaker, session_id) == before
    assert await roles(sessionmaker, session_id) == ["candidate", "assistant", "candidate"]


async def test_two_concurrent_commits_cannot_both_activate_the_constraint(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same commit twice at once: the session row lock serialises them, the
    loser finds the turn completed (``turn_not_running``) and writes nothing."""
    _pre_stage(monkeypatch, OUTAGE.id)
    real_commit = turn_commit.commit_turn
    outcomes: list[CommittedTurn | BaseException] = []

    async def commit_twice(maker: Maker, **kwargs: Any) -> CommittedTurn:
        both = await asyncio.gather(
            real_commit(maker, **kwargs), real_commit(maker, **kwargs), return_exceptions=True
        )
        outcomes.extend(both)
        [winner] = [o for o in both if isinstance(o, CommittedTurn)]
        return winner

    monkeypatch.setattr(turn_commit, "commit_turn", commit_twice)
    adapters = Adapters([adapter(FakeStructured.of(ASK))])
    async with serve(app_for(test_settings, adapters)) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        events = parse_sse((await post_turn(client, session_id, "A cache.")).text)

    assert events[-1].event == "turn_completed"
    [loser] = [o for o in outcomes if not isinstance(o, CommittedTurn)]
    assert isinstance(loser, InterviewError) and loser.code == "turn_not_running"
    assert len(await constraint_rows(sessionmaker, session_id)) == 1
    assert await roles(sessionmaker, session_id) == ["candidate", "assistant"]


# --- Sessions created before REA-21 ---------------------------------------------


async def test_a_version_3_session_keeps_taking_turns(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """M06 A2: a snapshot with the M01 rubric still loads, and is not rewritten."""
    used = adapter(FakeStructured.of(ASK, usage=USAGE))
    async with serve(app_for(test_settings, Adapters([used]))) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        async with sessionmaker() as db, db.begin():
            row = await db.get(InterviewSession, session_id)
            assert row is not None
            old = {**row.scenario_snapshot, "snapshot_schema_version": 3, "rubric": RUBRIC_V1}
            await db.execute(
                update(InterviewSession)
                .where(InterviewSession.id == session_id)
                .values(scenario_snapshot=old, snapshot_schema_version=3)
            )
        events = parse_sse((await post_turn(client, session_id, "A cache.")).text)
        state = await client.get(f"/api/sessions/{session_id}/state")

    assert events[-1].event == "turn_completed"
    assert state.status_code == 200
    async with sessionmaker() as db:
        row = await db.get(InterviewSession, session_id)
        assert row is not None
        assert row.scenario_snapshot == old


# --- Sessions created before REA-63 ------------------------------------------------------------


async def test_a_version_2_session_takes_turns_with_no_constraints(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """Approved 2026-12-09: a snapshot stored before the catalog existed reads as
    an empty catalog, and the session keeps taking turns."""
    used = adapter(FakeStructured.of(ASK, usage=USAGE))
    async with serve(app_for(test_settings, Adapters([used]))) as client:
        session_id = await _deep_dive_session(client, sessionmaker)
        async with sessionmaker() as db, db.begin():
            row = await db.get(InterviewSession, session_id)
            assert row is not None
            old = {**row.scenario_snapshot, "snapshot_schema_version": 2, "rubric": RUBRIC_V1}
            old["scenario"] = {k: v for k, v in old["scenario"].items() if k != "constraints"}
            await db.execute(
                update(InterviewSession)
                .where(InterviewSession.id == session_id)
                .values(scenario_snapshot=old, snapshot_schema_version=2)
            )
        events = parse_sse((await post_turn(client, session_id, "A cache.")).text)
        state = await client.get(f"/api/sessions/{session_id}/state")

    assert events[-1].event == "turn_completed"
    assert state.status_code == 200
    assert OUTAGE.title not in _texts(r for r, _ in used.structured_requests)
