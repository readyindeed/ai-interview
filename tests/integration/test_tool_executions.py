"""``tool_executions`` rows and ``tool_execution`` traces over the HTTP API (M05 D11; REA-85).

Real PostgreSQL, the scripted fake adapter, the real turn graph and routes,
keyless. One row per requested call: executed, rejected and ignored; each in
its own transaction, so the rows of a failed or cancelled attempt stay. No
argument, label or result value leaves ``debug_traces``.
"""

import json
import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from sqlalchemy import select, text

from app.config import Settings
from app.interview.workflow import runner
from app.llm.contracts import TextDelta
from app.llm.errors import AdapterError
from app.llm.fake import FakePause, FakeStream, FakeStructured
from app.observability.logging import REDACTED
from app.observability.models import DebugTrace, ToolExecution
from tests.conftest import serve
from tests.integration.test_canvas_inspection import graph, save_graph
from tests.integration.test_debug_traces import set_tracing
from tests.integration.test_decision_first_api import USAGE, Adapters, adapter, rows
from tests.integration.test_tool_loop import (
    ASK,
    CANVAS,
    capacity,
    decided,
    spies,  # noqa: F401  # the fixture: real tools behind spies
    tool_call,
    tool_step,
)
from tests.integration.test_turn_canvas import submit
from tests.integration.test_turn_commit import app_for, roles, session_state, set_session, types
from tests.integration.test_turns_api import (
    Maker,
    _stream_then_disconnect,
    _wait_until_not_running,
    new_session,
    parse_sse,
    post_retry,
    post_turn,
)

# Every test runs the real tools behind spies (``test_tool_loop``).
pytestmark = pytest.mark.usefixtures("spies")

ARG_SENTINEL = "SENTINEL-tool-arg-7c41"
LABEL_SENTINEL = "SENTINEL-canvas-label-2b9e"
SK_KEY = "sk-proj-" + "Q1w2E3r4T5y6U7i8O9p0"  # the shape of an OpenAI key, not a real one


@pytest.fixture(autouse=True)
def _no_cached_loggers() -> Iterator[None]:
    """As in ``test_debug_traces``: every app log line reaches ``caplog``."""
    cached = structlog.get_config()["cache_logger_on_first_use"]
    structlog.configure(cache_logger_on_first_use=False)
    yield
    structlog.configure(cache_logger_on_first_use=cached)


async def executions(sessionmaker: Maker, session_id: uuid.UUID) -> list[ToolExecution]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(ToolExecution)
            .where(ToolExecution.session_id == session_id)
            .order_by(ToolExecution.turn_attempt, ToolExecution.sequence)
        )
        return list(result.scalars())


async def tool_traces(sessionmaker: Maker, session_id: uuid.UUID) -> list[DebugTrace]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(DebugTrace)
            .where(DebugTrace.session_id == session_id, DebugTrace.kind == "tool_execution")
            .order_by(DebugTrace.created_at, DebugTrace.id)
        )
        return list(result.scalars())


async def _table_text(sessionmaker: Maker, table: str, session_id: uuid.UUID) -> str:
    async with sessionmaker() as db:
        found = await db.execute(
            # A fixed table name from this module, never input.
            text(f"SELECT row_to_json(t)::text FROM {table} t WHERE session_id = :s"),  # noqa: S608
            {"s": session_id},
        )
        return "\n".join(row for (row,) in found)


async def _decision_call_ids(sessionmaker: Maker, session_id: uuid.UUID) -> list[uuid.UUID]:
    return [r.id for r in await rows(sessionmaker, session_id) if r.task == "decision"]


async def _turn(client: Any, session_id: uuid.UUID, content: str = "1M users.") -> list[Any]:
    return parse_sse((await post_turn(client, session_id, content)).text)


async def _session(client: Any, sessionmaker: Maker, phase: str) -> uuid.UUID:
    session_id = await new_session(client)
    await set_session(sessionmaker, session_id, current_phase=phase)
    return session_id


# --- AC1: two iterations, three calls ---------------------------------------------------------


async def test_two_iterations_with_three_calls_give_three_correlated_rows(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    used = adapter(tool_step(capacity(1), capacity(2)), tool_step(capacity(3)), decided())
    async with serve(app_for(test_settings, Adapters([used]))) as client:
        session_id = await _session(client, sessionmaker, "capacity_estimation")
        events = await _turn(client, session_id)

    assert events[-1].event == "turn_completed"
    first_step, second_step, _ = await _decision_call_ids(sessionmaker, session_id)
    found = await executions(sessionmaker, session_id)
    assert [
        (r.iteration, r.sequence, r.llm_call_id, r.status, r.provider_tool_call_id) for r in found
    ] == [
        (1, 1, first_step, "succeeded", "call_1"),
        (1, 2, first_step, "succeeded", "call_2"),
        (2, 3, second_step, "succeeded", "call_3"),
    ]
    turn_id = events[0].payload["turn_id"]
    for row in found:
        assert (str(row.turn_id), row.turn_attempt, row.phase) == (
            turn_id,
            1,
            "capacity_estimation",
        )
        assert row.tool_name == "estimate_capacity"
        assert row.duration_ms is not None and row.duration_ms >= 0
        assert row.result_meta["schema_version"] == 1
        assert row.result_meta["fields_computed"] == 8
        assert row.result_meta["missing_inputs"] == 0
        assert row.result_meta["truncated"] is False
        assert row.result_meta["result_bytes"] > 0


# --- AC2: rejected calls ----------------------------------------------------------------------

STRAY = FakeStructured(ASK.model_dump_json(), usage=USAGE, tool_calls=(capacity(9),))


@pytest.mark.parametrize(
    ("phase", "script", "expected"),
    [
        pytest.param(
            "deep_dive",
            [tool_step(tool_call(1, "drop_tables", "{}")), decided()],
            [(1, 0, "unknown_tool")],
            id="unknown",
        ),
        pytest.param(
            "capacity_estimation",
            [tool_step(tool_call(1, "inspect_canvas", CANVAS)), decided()],
            [(1, 0, "tool_not_allowed_in_phase")],
            id="wrong-phase",
        ),
        pytest.param(
            "capacity_estimation",
            [
                tool_step(tool_call(1, "estimate_capacity", '{"daily_active_users": "x"}')),
                decided(),
            ],
            [(1, 0, "invalid_arguments")],
            id="invalid-arguments",
        ),
        pytest.param(
            "capacity_estimation",
            [
                tool_step(
                    capacity(1), tool_call(2, "estimate_capacity", capacity(1).arguments_raw)
                ),
                decided(),
            ],
            [(1, 0, "succeeded"), (1, 0, "duplicate_tool_call")],
            id="duplicate",
        ),
        pytest.param(
            "capacity_estimation",
            [tool_step(*(capacity(i) for i in range(7))), decided()],
            [(1, 0, "succeeded")] * 5 + [(1, 0, "tool_budget_exhausted")] * 2,
            id="over-budget",
        ),
        pytest.param(
            "capacity_estimation",
            [tool_step(capacity(1)), tool_step(capacity(2)), tool_step(capacity(3)), STRAY],
            [
                (1, 0, "succeeded"),
                (2, 1, "succeeded"),
                (3, 2, "succeeded"),
                (4, 3, "tool_budget_exhausted"),
            ],
            id="finalization-ignored",
        ),
        pytest.param(
            "problem_introduction",
            [STRAY],
            [(1, 0, "tool_not_allowed_in_phase")],
            id="tool-less-phase",
        ),
    ],
)
async def test_every_requested_call_gets_a_row_with_its_status(
    phase: str,
    script: list[FakeStructured],
    expected: list[tuple[int, int, str]],
    sessionmaker: Maker,
    test_settings: Settings,
) -> None:
    """``expected``: (iteration, index of the decision step's llm_calls row, status)."""
    used = adapter(*script)
    async with serve(app_for(test_settings, Adapters([used]))) as client:
        session_id = await _session(client, sessionmaker, phase)
        events = await _turn(client, session_id)

    assert events[-1].event == "turn_completed"
    steps = await _decision_call_ids(sessionmaker, session_id)
    found = await executions(sessionmaker, session_id)
    assert [(r.iteration, r.llm_call_id, r.status) for r in found] == [
        (iteration, steps[step], status) for iteration, step, status in expected
    ]
    assert [r.sequence for r in found] == list(range(1, len(expected) + 1))
    for row in found:
        assert (row.duration_ms is None) is (row.status != "succeeded")
        if row.status != "succeeded":
            assert set(row.result_meta) == {"schema_version", "result_bytes", "truncated"}


# --- AC3: failed, cancelled and retried attempts ----------------------------------------------


async def test_rows_of_a_failed_attempt_stay_and_the_retry_writes_the_next_attempt(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    broken = FakeStream((TextDelta(text="No"), AdapterError("x", code="provider_unavailable")))
    failing = adapter(tool_step(capacity(1)), decided(), streams=[broken])
    retry = adapter(tool_step(capacity(2), capacity(3)), decided())
    async with serve(app_for(test_settings, Adapters([failing, retry]))) as client:
        session_id = await _session(client, sessionmaker, "capacity_estimation")
        failed = await _turn(client, session_id)
        assert failed[-1].event == "error"
        turn_id = failed[0].payload["turn_id"]
        assert [
            (r.turn_attempt, r.sequence) for r in await executions(sessionmaker, session_id)
        ] == [(1, 1)]
        retried = parse_sse((await post_retry(client, session_id, turn_id)).text)

    assert retried[-1].event == "turn_completed"
    found = await executions(sessionmaker, session_id)
    assert [(r.turn_attempt, r.sequence, r.provider_tool_call_id) for r in found] == [
        (1, 1, "call_1"),
        (2, 1, "call_2"),
        (2, 2, "call_3"),
    ]
    assert {str(r.turn_id) for r in found} == {turn_id}


async def test_rows_of_a_cancelled_attempt_stay(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    slow = FakeStream((TextDelta(text="Imagine"), FakePause(30), TextDelta(text=" this.")))
    used = adapter(tool_step(capacity(1)), decided(), streams=[slow])
    app = app_for(test_settings, Adapters([used]))
    async with serve(app) as client:
        session_id = await _session(client, sessionmaker, "capacity_estimation")
        received = await _stream_then_disconnect(
            app,
            f"/api/sessions/{session_id}/turns",
            {"client_turn_id": str(uuid.uuid4()), "content": "1M users."},
        )

    events = parse_sse(received.decode())
    turn = await _wait_until_not_running(sessionmaker, events[0].payload["turn_id"])
    assert turn.status == "cancelled"
    [row] = await executions(sessionmaker, session_id)
    assert (row.turn_attempt, row.status) == (1, "succeeded")


# --- AC4: sentinels stay in debug_traces ------------------------------------------------------


@pytest.mark.parametrize("tracing", [False, True], ids=["tracing-off", "tracing-on"])
async def test_arguments_and_labels_reach_only_the_debug_trace_and_secrets_never(
    tracing: bool,
    sessionmaker: Maker,
    test_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    leaky = tool_call(2, "estimate_capacity", json.dumps({"note": f"{ARG_SENTINEL} {SK_KEY}"}))
    inspect = tool_call(1, "inspect_canvas", CANVAS)
    used = adapter(tool_step(inspect, leaky), decided())
    async with serve(app_for(test_settings, Adapters([used]))) as client:
        await set_tracing(client, enabled=tracing)
        session_id = await _session(client, sessionmaker, "deep_dive")
        await save_graph(
            sessionmaker, session_id, graph(["Gateway", LABEL_SENTINEL], [(1, 2), (2, 1)])
        )
        events = parse_sse((await submit(client, session_id, canvas_version=1)).text)
        await set_tracing(client, enabled=False)

    assert events[-1].event == "turn_completed"
    found = await executions(sessionmaker, session_id)
    assert [r.status for r in found] == ["succeeded", "invalid_arguments"]
    assert found[0].result_meta["labels_returned"] == 2
    metadata = "\n".join(
        [
            await _table_text(sessionmaker, "tool_executions", session_id),
            await _table_text(sessionmaker, "llm_calls", session_id),
            "\n".join(repr(record.msg) + record.getMessage() for record in caplog.records),
        ]
    )
    for value in (ARG_SENTINEL, LABEL_SENTINEL, SK_KEY):
        assert value not in metadata
    # The scan is not vacuous: one tool_executed line per call reached the logs.
    logged = [
        r.msg
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("event") == "tool_executed"
    ]
    assert [(line["sequence"], line["status"]) for line in logged] == [
        (1, "succeeded"),
        (2, "invalid_arguments"),
    ]

    traces = await tool_traces(sessionmaker, session_id)
    if not tracing:
        assert traces == []
        return
    decision_call = (await _decision_call_ids(sessionmaker, session_id))[0]
    assert [(t.llm_call_id, str(t.turn_id)) for t in traces] == [
        (decision_call, events[0].payload["turn_id"])
    ] * 2
    canvas_trace, leaky_trace = (t.payload for t in traces)
    assert LABEL_SENTINEL in json.loads(canvas_trace["result"])["result"]["labels"].values()
    assert ARG_SENTINEL in leaky_trace["arguments_raw"]
    assert REDACTED in leaky_trace["arguments_raw"]
    stored = json.dumps([t.payload for t in traces])
    assert SK_KEY not in stored


# --- AC5: toggling tracing mid-session --------------------------------------------------------


async def test_switching_tracing_on_mid_session_traces_only_later_turns_and_adds_no_call(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    turns = [adapter(tool_step(capacity(i)), decided()) for i in (1, 2)]
    async with serve(app_for(test_settings, Adapters(turns))) as client:
        session_id = await _session(client, sessionmaker, "capacity_estimation")
        await set_tracing(client, enabled=False)
        assert (await _turn(client, session_id))[-1].event == "turn_completed"
        calls_off = len(await rows(sessionmaker, session_id))
        assert await tool_traces(sessionmaker, session_id) == []

        await set_tracing(client, enabled=True)
        assert (await _turn(client, session_id, "More users."))[-1].event == "turn_completed"
        await set_tracing(client, enabled=False)

    calls_on = len(await rows(sessionmaker, session_id)) - calls_off
    assert calls_off == calls_on == 3  # two decision steps and one response, each turn
    [trace] = await tool_traces(sessionmaker, session_id)
    second = (await executions(sessionmaker, session_id))[-1]
    assert (trace.turn_id, trace.payload["provider_tool_call_id"]) == (second.turn_id, "call_2")


# --- AC6: a failing metadata write changes nothing --------------------------------------------


async def _outcome(sessionmaker: Maker, session_id: uuid.UUID, events: list[Any]) -> Any:
    calls = [(r.task, r.status) for r in await rows(sessionmaker, session_id)]
    state = await session_state(sessionmaker, session_id)
    return (
        types(events),
        calls,
        await roles(sessionmaker, session_id),
        (state.current_phase, state.state_version, state.phase_turn_count),
    )


async def test_a_failing_metadata_write_leaves_the_turn_result_identical(
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    outcomes = []
    for broken in (False, True):
        if broken:

            async def refuse(*args: object) -> None:
                raise OSError("database is gone")

            monkeypatch.setattr(runner, "record_tool_execution", refuse)
        used = adapter(tool_step(capacity(1), capacity(2)), tool_step(capacity(3)), decided())
        async with serve(app_for(test_settings, Adapters([used]))) as client:
            session_id = await _session(client, sessionmaker, "capacity_estimation")
            events = await _turn(client, session_id)
        outcomes.append(await _outcome(sessionmaker, session_id, events))
        assert len(await executions(sessionmaker, session_id)) == (0 if broken else 3)

    assert outcomes[0] == outcomes[1]
    assert outcomes[1][0][-1] == "turn_completed"
    failures = [
        r.msg
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("event") == "tool_execution_record_failed"
    ]
    assert [f["error_type"] for f in failures] == ["OSError"] * 3
