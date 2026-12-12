"""Session lifecycle: pause, resume, finish and the state view (REA-17; M02 D2, D5, D7, D12).

Real PostgreSQL, fake adapter mode, no provider key. The HTTP tests use the
routes; the time tests call ``app.interview.lifecycle`` directly with explicit
``now`` values, so paused time is measured exactly.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.factory import create_app
from app.interview import lifecycle, service
from app.interview.models import InterviewSession, PhaseTransition, Turn
from app.observability.models import LlmCall
from app.reports.models import CriterionResultRow, FeedbackReport, ReportJob
from tests.conftest import serve
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

MUTATION = {"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class NoGateways:
    """A gateway factory that fails the test when anything asks for a model."""

    calls = 0

    def __call__(self, *args: object) -> Any:
        NoGateways.calls += 1
        raise AssertionError("a lifecycle call must not build an LLM gateway")


@pytest.fixture
async def client(sessionmaker: Maker, test_settings: Settings) -> Any:
    app = create_app(fake_mode(test_settings), gateway_factory=NoGateways())
    NoGateways.calls = 0
    async with serve(app) as c:
        yield c
    assert NoGateways.calls == 0


async def new_session(client: httpx.AsyncClient) -> uuid.UUID:
    created = await client.post(
        "/api/sessions", json={"scenario_id": SCENARIO_ID, "provider": "openai"}, headers=MUTATION
    )
    assert created.status_code == 201
    return uuid.UUID(created.json()["id"])


async def call(
    client: httpx.AsyncClient, session_id: uuid.UUID, action: str, **body: Any
) -> httpx.Response:
    return await client.post(f"/api/sessions/{session_id}/{action}", json=body, headers=MUTATION)


def code(response: httpx.Response) -> str:
    assert response.status_code == 409, response.text
    value: str = response.json()["error"]["code"]
    return value


async def _row(sessionmaker: Maker, session_id: uuid.UUID) -> InterviewSession:
    async with sessionmaker() as db:
        row = await db.get(InterviewSession, session_id)
    assert row is not None
    return row


async def _set(sessionmaker: Maker, session_id: uuid.UUID, **values: Any) -> None:
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession).where(InterviewSession.id == session_id).values(**values)
        )


# --- GET /state ------------------------------------------------------------------------------


async def test_state_of_a_new_session(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    response = await client.get(f"/api/sessions/{session_id}/state")
    assert response.status_code == 200
    view = response.json()
    assert view["status"] == "active"
    assert view["completion_kind"] is None
    assert view["current_phase"] == "problem_introduction"
    assert [(p["id"], p["state"]) for p in view["phases"]] == [
        ("problem_introduction", "current"),
        ("requirements_clarification", "pending"),
        ("capacity_estimation", "pending"),
        ("high_level_design", "pending"),
        ("deep_dive", "pending"),
        ("tradeoffs_wrapup", "pending"),
    ]
    assert view["phase_turn_count"] == 0
    assert view["phase_turn_limit"] == 3
    assert view["soft_target_s"] == 180
    assert view["active_elapsed_s"] >= 0
    assert view["over_soft_target"] is False
    assert view["state_version"] == 1
    # No checklist labels or counts during the interview.
    assert "restates-the-problem" not in response.text


async def test_a_new_session_starts_in_the_first_phase(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    row = await _row(sessionmaker, await new_session(client))
    assert row.current_phase == "problem_introduction"
    assert row.phase_turn_count == 0
    assert row.phase_active_ms == 0
    assert row.active_since is not None
    assert row.completion_kind is None
    assert row.domain_state == {"schema_version": "state.v1", "coverage": {}, "hints_used": {}}


async def test_unknown_session(client: httpx.AsyncClient) -> None:
    missing = uuid.uuid4()
    assert (await client.get(f"/api/sessions/{missing}/state")).status_code == 404
    for action, body in [
        ("pause", {"expected_state_version": 1}),
        ("resume", {"expected_state_version": 1}),
        ("finish", {"expected_state_version": 1, "confirm": True}),
    ]:
        response = await call(client, missing, action, **body)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "session_not_found"


# --- pause and resume --------------------------------------------------------------------------


async def test_pause_and_resume(client: httpx.AsyncClient, sessionmaker: Maker) -> None:
    session_id = await new_session(client)

    paused = await call(client, session_id, "pause", expected_state_version=1)
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"
    assert paused.json()["state_version"] == 2
    assert (await _row(sessionmaker, session_id)).active_since is None

    assert code(await call(client, session_id, "pause", expected_state_version=2)) == (
        "session_paused"
    )

    resumed = await call(client, session_id, "resume", expected_state_version=2)
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "active"
    assert resumed.json()["state_version"] == 3
    assert (await _row(sessionmaker, session_id)).active_since is not None

    # Q7: resuming a session that is not paused is a stale client view.
    assert code(await call(client, session_id, "resume", expected_state_version=3)) == (
        "state_conflict"
    )
    state = await client.get(f"/api/sessions/{session_id}/state")
    assert state.json()["state_version"] == 3


async def test_a_stale_state_version_is_a_conflict(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    assert code(await call(client, session_id, "pause", expected_state_version=5)) == (
        "state_conflict"
    )
    await call(client, session_id, "pause", expected_state_version=1)
    assert code(await call(client, session_id, "resume", expected_state_version=1)) == (
        "state_conflict"
    )
    assert code(
        await call(client, session_id, "finish", expected_state_version=1, confirm=True)
    ) == ("state_conflict")
    row = await _row(sessionmaker, session_id)
    assert (row.status, row.state_version) == ("paused", 2)  # nothing changed


async def test_a_running_turn_blocks_pause_and_finish(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    await service.begin_turn(
        sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="hello"
    )
    assert code(await call(client, session_id, "pause", expected_state_version=1)) == (
        "turn_in_progress"
    )
    # A stale version is checked after the running turn (spec §11 order).
    assert code(
        await call(client, session_id, "finish", expected_state_version=9, confirm=True)
    ) == ("turn_in_progress")
    assert (await _row(sessionmaker, session_id)).status == "active"


async def test_a_running_turn_blocks_resume(client: httpx.AsyncClient, sessionmaker: Maker) -> None:
    """Spec §3: pause, resume and finish all need no running turn. Since T04
    (REA-23) turn start refuses a paused session, so the API cannot reach this
    state any more; the test builds it directly (a turn left running from
    before the pause) to keep resume's own check covered."""
    session_id = await new_session(client)
    await service.begin_turn(
        sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="hello"
    )
    await _set(sessionmaker, session_id, status="paused", active_since=None)
    assert code(await call(client, session_id, "resume", expected_state_version=1)) == (
        "turn_in_progress"
    )


async def test_the_state_view_reads_one_consistent_snapshot(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    """GET /state takes a shared lock on the session row, so a finish running
    at the same time is seen whole or not at all."""
    import asyncio

    session_id = await new_session(client)
    async with sessionmaker() as db, db.begin():
        await db.execute(
            select(InterviewSession).where(InterviewSession.id == session_id).with_for_update()
        )
        reader = asyncio.create_task(lifecycle.get_state(sessionmaker, session_id, now=T0))
        await asyncio.sleep(0.2)
        assert not reader.done()  # waits for the writer's lock
    view = await reader
    assert view.status == "active"


async def test_paused_time_is_excluded_from_phase_active_ms(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    await _set(sessionmaker, session_id, active_since=T0)
    maker = sessionmaker

    view = await lifecycle.pause(
        maker, session_id=session_id, expected_state_version=1, now=T0 + timedelta(seconds=5)
    )
    assert view.active_elapsed_s == 5
    assert (await _row(maker, session_id)).phase_active_ms == 5000

    # An hour paused counts for nothing.
    view = await lifecycle.get_state(maker, session_id, now=T0 + timedelta(hours=1))
    assert view.active_elapsed_s == 5
    view = await lifecycle.resume(
        maker, session_id=session_id, expected_state_version=2, now=T0 + timedelta(hours=1)
    )
    assert view.active_elapsed_s == 5
    row = await _row(maker, session_id)
    assert row.active_since == T0 + timedelta(hours=1)

    view = await lifecycle.get_state(
        maker, session_id, now=T0 + timedelta(hours=1, seconds=2, milliseconds=500)
    )
    assert view.active_elapsed_s == 7
    view = await lifecycle.pause(
        maker,
        session_id=session_id,
        expected_state_version=3,
        now=T0 + timedelta(hours=1, seconds=3, milliseconds=250),
    )
    assert (await _row(maker, session_id)).phase_active_ms == 8250
    assert view.active_elapsed_s == 8


async def test_over_soft_target_never_closes_the_session(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    await _set(sessionmaker, session_id, active_since=T0)
    view = await lifecycle.get_state(sessionmaker, session_id, now=T0 + timedelta(hours=5))
    assert view.over_soft_target is True
    assert view.status == "active"
    assert (await _row(sessionmaker, session_id)).status == "active"


# --- finish ------------------------------------------------------------------------------------


async def _in_requirements(sessionmaker: Maker, session_id: uuid.UUID) -> None:
    """Moves a fresh session to requirements_clarification with one item met,
    as two turns would have (T04 owns the real commit)."""
    async with sessionmaker() as db, db.begin():
        db.add(
            PhaseTransition(
                session_id=session_id,
                from_phase="problem_introduction",
                to_phase="requirements_clarification",
                exit_reason="coverage_met",
                unmet_item_ids=[],
                coverage_snapshot={"restates-the-problem": "met"},
            )
        )
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session_id)
            .values(
                current_phase="requirements_clarification",
                phase_turn_count=2,
                domain_state={
                    "schema_version": "state.v1",
                    "coverage": {
                        "problem_introduction": {"restates-the-problem": "met"},
                        "requirements_clarification": {
                            "core-functions": "met",
                            "scope-decisions": "partial",
                        },
                    },
                    "hints_used": {},
                },
            )
        )


async def _report_records(sessionmaker: Maker) -> list[int]:
    async with sessionmaker() as db:
        return [
            (await db.execute(select(func.count()).select_from(table))).scalar_one()
            for table in (ReportJob, FeedbackReport, CriterionResultRow)
        ]


@pytest.mark.parametrize("pause_first", [False, True], ids=["active", "paused"])
async def test_early_finish(
    client: httpx.AsyncClient, sessionmaker: Maker, pause_first: bool
) -> None:
    session_id = await new_session(client)
    await _in_requirements(sessionmaker, session_id)
    version = 1
    if pause_first:
        await call(client, session_id, "pause", expected_state_version=1)
        version = 2

    finished = await call(
        client, session_id, "finish", expected_state_version=version, confirm=True
    )
    assert finished.status_code == 200
    view = finished.json()
    assert view["status"] == "completed"
    assert view["completion_kind"] == "early_finish"
    assert view["current_phase"] == "completed"
    assert [(p["id"], p["state"], p["exit_reason"]) for p in view["phases"]] == [
        ("problem_introduction", "done", "coverage_met"),
        ("requirements_clarification", "done", "early_finish"),
        ("capacity_estimation", "pending", None),
        ("high_level_design", "pending", None),
        ("deep_dive", "pending", None),
        ("tradeoffs_wrapup", "pending", None),
    ]
    assert view["phase_turn_limit"] is None
    assert view["active_elapsed_s"] == 0
    assert view["state_version"] == version + 1

    row = await _row(sessionmaker, session_id)
    assert row.completed_at is not None
    assert row.active_since is None
    async with sessionmaker() as db:
        transitions = (
            (
                await db.execute(
                    select(PhaseTransition)
                    .where(PhaseTransition.session_id == session_id)
                    .order_by(PhaseTransition.created_at)
                )
            )
            .scalars()
            .all()
        )
        llm_calls = await db.scalar(select(func.count()).select_from(LlmCall))
    last = transitions[-1]
    assert (last.from_phase, last.to_phase, last.exit_reason, last.turn_id) == (
        "requirements_clarification",
        "completed",
        "early_finish",
        None,
    )
    # Unmet required items of the phase where it stopped, in checklist order.
    assert last.unmet_item_ids == ["scope-decisions", "read-write-ratio", "non-functional-needs"]
    assert last.coverage_snapshot == {"core-functions": "met", "scope-decisions": "partial"}
    assert len(transitions) == 2  # phases never reached get no row

    # D2: ending an interview makes no LLM call and creates no report record.
    assert llm_calls == 0
    assert await _report_records(sessionmaker) == [0, 0, 0]


@pytest.mark.parametrize(
    ("resume", "expected_ms"), [(True, 90_000), (False, 60_000)], ids=["active", "paused"]
)
async def test_early_finish_stores_the_active_time_of_the_phase_it_ends(
    client: httpx.AsyncClient, sessionmaker: Maker, resume: bool, expected_ms: int
) -> None:
    """REA-144: the row keeps the phase's active time; paused time never counts.

    60 s active, an hour paused, then (if resumed) 30 s active before the finish.
    """
    session_id = await new_session(client)
    await _set(sessionmaker, session_id, active_since=T0)
    await lifecycle.pause(
        sessionmaker, session_id=session_id, expected_state_version=1, now=T0 + timedelta(minutes=1)
    )
    version = 2
    finish_at = T0 + timedelta(hours=1, minutes=1)
    if resume:
        await lifecycle.resume(
            sessionmaker, session_id=session_id, expected_state_version=2, now=finish_at
        )
        version, finish_at = 3, finish_at + timedelta(seconds=30)

    await lifecycle.finish(
        sessionmaker, session_id=session_id, expected_state_version=version, now=finish_at
    )

    async with sessionmaker() as db:
        (transition,) = (
            await db.execute(
                select(PhaseTransition).where(PhaseTransition.session_id == session_id)
            )
        ).scalars()
    assert (transition.from_phase, transition.exit_reason, transition.active_ms) == (
        "problem_introduction",
        "early_finish",
        expected_ms,
    )
    # The session's own counter is reset, as on every phase change.
    assert (await _row(sessionmaker, session_id)).phase_active_ms == 0


@pytest.mark.parametrize("confirm", [False, "true", 1, None])
async def test_finish_needs_confirm_true(client: httpx.AsyncClient, confirm: Any) -> None:
    session_id = await new_session(client)
    response = await call(client, session_id, "finish", expected_state_version=1, confirm=confirm)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    missing = await call(client, session_id, "finish", expected_state_version=1)
    assert missing.status_code == 422


@pytest.mark.parametrize(
    "body",
    [{}, {"expected_state_version": "1"}, {"expected_state_version": 1, "extra": True}],
)
async def test_lifecycle_body_is_validated(client: httpx.AsyncClient, body: Any) -> None:
    session_id = await new_session(client)
    response = await call(client, session_id, "pause", **body)
    assert response.status_code == 422


async def test_a_completed_session_refuses_every_change(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    await call(client, session_id, "finish", expected_state_version=1, confirm=True)
    # session_completed comes before state_conflict, whatever the version.
    for version in (2, 1):
        for action, body in [
            ("pause", {}),
            ("resume", {}),
            ("finish", {"confirm": True}),
        ]:
            response = await call(
                client, session_id, action, expected_state_version=version, **body
            )
            assert code(response) == "session_completed"
    state = await client.get(f"/api/sessions/{session_id}/state")
    assert state.status_code == 200
    assert state.json()["status"] == "completed"
    async with sessionmaker() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(PhaseTransition)
            .where(PhaseTransition.session_id == session_id)
        )
    assert count == 1


async def test_paused_comes_before_a_stale_version(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    await call(client, session_id, "pause", expected_state_version=1)
    assert code(await call(client, session_id, "pause", expected_state_version=1)) == (
        "session_paused"
    )


async def test_outdated_sessions_answer_session_outdated(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    """P3, approved 2026-11-30: a version 1 snapshot also refuses the M02 endpoints."""
    session_id = await new_session(client)
    await _set(sessionmaker, session_id, snapshot_schema_version=1)
    assert code(await client.get(f"/api/sessions/{session_id}/state")) == "session_outdated"
    for action, body in [
        ("pause", {"expected_state_version": 1}),
        ("resume", {"expected_state_version": 1}),
        ("finish", {"expected_state_version": 1, "confirm": True}),
    ]:
        assert code(await call(client, session_id, action, **body)) == "session_outdated"
    row = await _row(sessionmaker, session_id)
    assert (row.status, row.state_version) == ("active", 1)


async def test_lifecycle_posts_follow_the_csrf_rules(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    response = await client.post(
        f"/api/sessions/{session_id}/pause",
        json={"expected_state_version": 1},
        headers={"Origin": "http://127.0.0.1:8000"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_rejected"


async def test_concurrent_lifecycle_calls_change_the_version_once(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    """D7: the row lock and the compare-and-set let one of two racing calls win."""
    import asyncio

    session_id = await new_session(client)
    results = await asyncio.gather(
        lifecycle.pause(sessionmaker, session_id=session_id, expected_state_version=1, now=T0),
        lifecycle.finish(sessionmaker, session_id=session_id, expected_state_version=1, now=T0),
        return_exceptions=True,
    )
    errors = [r for r in results if isinstance(r, service.InterviewError)]
    assert len(errors) == 1
    assert errors[0].code in {"state_conflict", "session_paused", "session_completed"}
    assert (await _row(sessionmaker, session_id)).state_version == 2


async def test_finishing_leaves_turns_alone(client: httpx.AsyncClient, sessionmaker: Maker) -> None:
    session_id = await new_session(client)
    begun = await service.begin_turn(
        sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="hello"
    )
    await service.fail_turn(
        sessionmaker, turn_id=begun.turn.id, attempt=begun.turn.attempt_count, code="x"
    )
    finished = await call(client, session_id, "finish", expected_state_version=1, confirm=True)
    assert finished.status_code == 200
    async with sessionmaker() as db:
        turn = await db.get(Turn, begun.turn.id)
    assert turn is not None
    assert turn.status == "failed"
