"""The Alembic environment and the empty baseline revision."""

import asyncio
import logging
import os
import subprocess
import sys
import uuid
from typing import Any

import pytest
from alembic import command
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.persistence.readiness import current_heads
from tests.integration.conftest import (
    REPO_ROOT,
    alembic_config,
    database_destination,
    settings_for,
)
from tests.integration.interview_fixtures import clear_interview_tables
from tests.outbound_guard import GUARDED_MAIN, OutboundConnectionBlocked, guarded

HEAD = "0008_tool_execution_trace"

# alembic's command functions run env.py, which calls asyncio.run(). That is not
# allowed inside a running event loop, so async tests call them in a thread.


async def _revision(engine: AsyncEngine) -> tuple[str, ...]:
    async with engine.connect() as connection:
        return await current_heads(connection)


async def test_upgrade_downgrade_round_trip(
    engine: AsyncEngine, test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    config = alembic_config(test_settings)
    caplog.set_level(logging.INFO, logger="alembic")
    try:
        # Start from a database with no revision applied.
        await asyncio.to_thread(command.downgrade, config, "base")
        assert await _revision(engine) == ()

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == (HEAD,)

        caplog.clear()
        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == (HEAD,)
        assert "Running upgrade" not in caplog.text  # the second run is a no-op

        await asyncio.to_thread(command.downgrade, config, "base")
        assert await _revision(engine) == ()

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == (HEAD,)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def _sql(engine: AsyncEngine, statement: str, **params: Any) -> list[Any]:
    async with engine.begin() as connection:
        result = await connection.execute(text(statement), params)
        return list(result.all()) if result.returns_rows else []


async def test_m01_sessions_are_upgraded_and_m01_check_is_restored(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """0004_interview_state (D6): an M01 session gets the first phase, a zero
    count and an empty state.v1 domain state. Downgrade restores M01's CHECK."""
    config = alembic_config(test_settings)
    session_id = uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        await asyncio.to_thread(command.downgrade, config, "0003_llm_calls")
        await _sql(
            engine,
            "INSERT INTO interview_sessions (id, scenario_id, scenario_version,"
            " scenario_content_hash, scenario_snapshot, snapshot_schema_version, provider,"
            " model_config, app_version)"
            " VALUES (:id, 's', 1, 'h', '{}', 1, 'openai', '{}', '0')",
            id=session_id,
        )
        await asyncio.to_thread(command.upgrade, config, "head")
        [row] = await _sql(
            engine,
            "SELECT status, current_phase, phase_turn_count, phase_active_ms,"
            " active_since IS NOT NULL, completion_kind, domain_state, state_version"
            " FROM interview_sessions",
        )
        assert tuple(row) == (
            "active",
            "problem_introduction",
            0,
            0,
            True,
            None,
            {"schema_version": "state.v1", "coverage": {}, "hints_used": {}},
            1,
        )

        await _sql(
            engine,
            "UPDATE interview_sessions SET status = 'paused', active_since = NULL",
        )
        # A paused session has no M01 status: downgrade refuses and changes nothing
        # (the whole downgrade, the later revisions' steps included, is one transaction).
        with pytest.raises(IntegrityError):
            await asyncio.to_thread(command.downgrade, config, "0003_llm_calls")
        assert await _revision(engine) == (HEAD,)

        await _sql(
            engine,
            "UPDATE interview_sessions SET status = 'active', active_since = now()",
        )
        await asyncio.to_thread(command.downgrade, config, "0003_llm_calls")
        with pytest.raises(IntegrityError):
            await _sql(engine, "UPDATE interview_sessions SET status = 'paused'")
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await clear_interview_tables(engine)


SHA = "a" * 64
SESSION_INSERT = (
    "INSERT INTO interview_sessions (id, scenario_id, scenario_version,"
    " scenario_content_hash, scenario_snapshot, snapshot_schema_version, provider,"
    " model_config, app_version)"
    " VALUES (:id, 's', 1, 'h', '{}', 1, 'openai', '{}', '0')"
)
LLM_CALL_INSERT = (
    "INSERT INTO llm_calls (id, task, profile, provider, adapter, model_requested, prompt_id,"
    " prompt_version, prompt_sha256, context_meta, params, attempt, status, started_at,"
    " finished_at)"
    " VALUES (:id, 'summary', 'fast', 'openai', 'fake', 'm', 'summary', 'summary@1', :sha,"
    " CAST(:meta AS jsonb), '{}', 1, 'succeeded', now(), now())"
)
SUMMARY_INSERT = (
    "INSERT INTO phase_summaries (id, session_id, phase, source_first_message_id,"
    " source_last_message_id, source_transcript_sha256, content, prompt_version, llm_call_id)"
    " VALUES (:id, :session_id, :phase, :first, :last, :sha, CAST(:content AS jsonb),"
    " 'summary@1', :llm_call_id)"
)
TRACE_INSERT = (
    "INSERT INTO debug_traces (id, session_id, turn_id, report_job_id, llm_call_id,"
    " execution_id, kind, payload, payload_bytes, truncated, redaction_version)"
    " VALUES (:id, :session_id, NULL, :report_job_id, :llm_call_id, :execution_id, :kind,"
    " '{}', :payload_bytes, false, 'redaction.v1')"
)


def _summary(session_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "session_id": session_id,
        "phase": "requirements_clarification",
        "first": uuid.uuid4(),
        "last": uuid.uuid4(),
        "sha": SHA,
        "content": '{"schema_version": 1, "summary_text": "s", "facts": []}',
        "llm_call_id": None,
    }
    values.update(overrides)
    return values


def _trace(session_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "session_id": session_id,
        # A report job id is a plain uuid until M06: no table to point at yet.
        "report_job_id": uuid.uuid4(),
        "llm_call_id": None,
        "execution_id": uuid.uuid4(),
        "kind": "prompt_rendered",
        "payload_bytes": 2,
    }
    values.update(overrides)
    return values


async def test_0005_context_tables_columns_and_constraints(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """M03 D7 (REA-18): phase summaries, debug traces and the new llm_calls columns."""
    config = alembic_config(test_settings)
    session_id, call_id = uuid.uuid4(), uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        await _sql(engine, SESSION_INSERT, id=session_id)
        await _sql(engine, LLM_CALL_INSERT, id=call_id, sha=SHA, meta='{"schema_version": 1}')
        await _sql(engine, SUMMARY_INSERT, **_summary(session_id, llm_call_id=call_id))
        # A summary whose call was not recorded is allowed (the recorder is best effort).
        await _sql(engine, SUMMARY_INSERT, **_summary(session_id, phase="problem_introduction"))
        await _sql(engine, TRACE_INSERT, **_trace(session_id, llm_call_id=call_id))

        refused = [
            (SUMMARY_INSERT, _summary(session_id)),  # UNIQUE(session_id, phase)
            (SUMMARY_INSERT, _summary(session_id, phase="completed")),
            (SUMMARY_INSERT, _summary(session_id, phase="deep_dive", sha="xyz")),
            (SUMMARY_INSERT, _summary(uuid.uuid4(), phase="deep_dive")),  # unknown session
            (SUMMARY_INSERT, _summary(session_id, phase="deep_dive", llm_call_id=uuid.uuid4())),
            (TRACE_INSERT, _trace(session_id, kind="raw_audio")),
            (TRACE_INSERT, _trace(session_id, payload_bytes=-1)),
            (TRACE_INSERT, _trace(uuid.uuid4())),
            (LLM_CALL_INSERT, {"id": uuid.uuid4(), "sha": "ABC", "meta": None}),
        ]
        for statement, params in refused:
            with pytest.raises(IntegrityError):
                await _sql(engine, statement, **params)

        [(count,)] = await _sql(
            engine,
            "SELECT count(*) FROM pg_indexes WHERE tablename = 'debug_traces'"
            " AND indexdef LIKE '%(session_id, created_at)%'",
        )
        assert count == 1

        # Deleting a session removes its summaries and traces (cascade); the call stays.
        await _sql(engine, "DELETE FROM interview_sessions WHERE id = :id", id=session_id)
        for table in ("phase_summaries", "debug_traces"):
            assert await _sql(engine, f"SELECT id FROM {table}") == []  # noqa: S608
        [row] = await _sql(engine, "SELECT prompt_sha256, context_meta FROM llm_calls")
        assert tuple(row) == (SHA, {"schema_version": 1})

        await asyncio.to_thread(command.downgrade, config, "0004_interview_state")
        [(tables,)] = await _sql(
            engine,
            "SELECT count(*) FROM information_schema.tables"
            " WHERE table_name IN ('phase_summaries', 'debug_traces')",
        )
        [(columns,)] = await _sql(
            engine,
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'llm_calls'"
            " AND column_name IN ('prompt_sha256', 'context_meta')",
        )
        assert (tables, columns) == (0, 0)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await clear_interview_tables(engine)


EMPTY_GRAPH = '{"schema_version": 1, "nodes": [], "edges": []}'
EMPTY_LAYOUT = '{"nodes": {}, "edges": {}}'
DRAFT_INSERT = (
    "INSERT INTO canvas_drafts (session_id, schema_version, semantic_graph, layout)"
    " VALUES (:session_id, 1, CAST(:graph AS jsonb), CAST(:layout AS jsonb))"
)
REVISION_INSERT = (
    "INSERT INTO canvas_revisions (id, session_id, revision_no, source_draft_version,"
    " schema_version, content_hash, semantic_graph, layout, node_count, edge_count, reason)"
    " VALUES (:id, :session_id, :revision_no, :source_draft_version, 1, :content_hash,"
    " CAST(:graph AS jsonb), CAST(:layout AS jsonb), :node_count, :edge_count, :reason)"
)
TURN_INSERT = (
    "INSERT INTO turns (id, session_id, seq, client_turn_id, status, workflow_version,"
    " canvas_revision_id)"
    " VALUES (:id, :session_id, 1, :client_turn_id, 'running', 'w', :revision_id)"
)


def _revision_row(session_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "session_id": session_id,
        "revision_no": 1,
        "source_draft_version": 0,
        "content_hash": SHA,
        "graph": EMPTY_GRAPH,
        "layout": EMPTY_LAYOUT,
        "node_count": 0,
        "edge_count": 0,
        "reason": "turn_submission",
    }
    values.update(overrides)
    return values


async def _canvas_objects(engine: AsyncEngine) -> tuple[int, int, int, int]:
    """Tables, the trigger function, the trigger and the turns column of 0006_canvas."""
    [row] = await _sql(
        engine,
        "SELECT"
        " (SELECT count(*) FROM information_schema.tables"
        "  WHERE table_name IN ('canvas_drafts', 'canvas_revisions')),"
        " (SELECT count(*) FROM pg_proc WHERE proname = 'canvas_revisions_immutable'),"
        " (SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_canvas_revisions_immutable'),"
        " (SELECT count(*) FROM information_schema.columns"
        "  WHERE table_name = 'turns' AND column_name = 'canvas_revision_id')",
    )
    return tuple(row)


async def test_0006_canvas_tables_trigger_and_constraints(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """M04 D7 (REA-33): drafts, immutable revisions and the turn FK."""
    config = alembic_config(test_settings)
    session_id, other_session = uuid.uuid4(), uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        assert await _canvas_objects(engine) == (2, 1, 1, 1)
        for sid in (session_id, other_session):
            await _sql(engine, SESSION_INSERT, id=sid)

        # The draft starts at version 0 and gets its timestamp from the database.
        await _sql(
            engine, DRAFT_INSERT, session_id=session_id, graph=EMPTY_GRAPH, layout=EMPTY_LAYOUT
        )
        [draft] = await _sql(engine, "SELECT version, updated_at IS NOT NULL FROM canvas_drafts")
        assert tuple(draft) == (0, True)

        revision = _revision_row(session_id)
        await _sql(engine, REVISION_INSERT, **revision)
        # The same number in another session is fine: numbers are per session.
        await _sql(engine, REVISION_INSERT, **_revision_row(other_session))

        refused = [
            (
                DRAFT_INSERT,
                {"session_id": session_id, "graph": EMPTY_GRAPH, "layout": EMPTY_LAYOUT},
            ),
            (
                DRAFT_INSERT,
                {"session_id": uuid.uuid4(), "graph": EMPTY_GRAPH, "layout": EMPTY_LAYOUT},
            ),
            (REVISION_INSERT, _revision_row(session_id)),  # UNIQUE(session_id, revision_no)
            (REVISION_INSERT, _revision_row(uuid.uuid4())),  # unknown session
            (REVISION_INSERT, _revision_row(session_id, revision_no=2, reason="manual")),
            (REVISION_INSERT, _revision_row(session_id, revision_no=0)),
            (REVISION_INSERT, _revision_row(session_id, revision_no=2, content_hash="A" * 64)),
            (REVISION_INSERT, _revision_row(session_id, revision_no=2, source_draft_version=-1)),
            (REVISION_INSERT, _revision_row(session_id, revision_no=2, node_count=-1)),
            (REVISION_INSERT, _revision_row(session_id, revision_no=2, edge_count=-1)),
        ]
        for statement, params in refused:
            with pytest.raises(IntegrityError):
                await _sql(engine, statement, **params)
        with pytest.raises(IntegrityError):
            await _sql(engine, "UPDATE canvas_drafts SET version = -1")
        await _sql(
            engine,
            REVISION_INSERT,
            **_revision_row(session_id, revision_no=2, reason="report_request"),
        )

        # D7: a revision never changes after insert, not even to the same value.
        for statement in (
            "UPDATE canvas_revisions SET node_count = 5 WHERE id = :id",
            "UPDATE canvas_revisions SET reason = reason WHERE id = :id",
        ):
            with pytest.raises(DBAPIError, match="canvas_revisions rows are immutable"):
                await _sql(engine, statement, id=revision["id"])
        [(node_count,)] = await _sql(
            engine, "SELECT node_count FROM canvas_revisions WHERE id = :id", id=revision["id"]
        )
        assert node_count == 0

        # Turns created before M04 have no revision; a referenced revision cannot
        # be deleted on its own (ON DELETE RESTRICT).
        await _sql(
            engine,
            TURN_INSERT.replace(":revision_id", "NULL"),
            id=uuid.uuid4(),
            session_id=other_session,
            client_turn_id=uuid.uuid4(),
        )
        await _sql(
            engine,
            TURN_INSERT,
            id=uuid.uuid4(),
            session_id=session_id,
            client_turn_id=uuid.uuid4(),
            revision_id=revision["id"],
        )
        with pytest.raises(IntegrityError):
            await _sql(engine, "DELETE FROM canvas_revisions WHERE id = :id", id=revision["id"])
        with pytest.raises(IntegrityError):
            await _sql(
                engine,
                TURN_INSERT,
                id=uuid.uuid4(),
                session_id=session_id,
                client_turn_id=uuid.uuid4(),
                revision_id=uuid.uuid4(),
            )

        # Deleting a session removes its draft (cascade). Revisions keep a plain
        # FK, so a session with revisions is not deleted (as with its turns).
        await _sql(engine, "DELETE FROM canvas_revisions WHERE session_id = :id", id=other_session)
        await _sql(engine, "DELETE FROM turns WHERE session_id = :id", id=other_session)
        await _sql(
            engine, DRAFT_INSERT, session_id=other_session, graph=EMPTY_GRAPH, layout=EMPTY_LAYOUT
        )
        await _sql(engine, "DELETE FROM interview_sessions WHERE id = :id", id=other_session)
        assert (
            await _sql(
                engine, "SELECT 1 FROM canvas_drafts WHERE session_id = :id", id=other_session
            )
            == []
        )
        with pytest.raises(IntegrityError):
            await _sql(engine, "DELETE FROM interview_sessions WHERE id = :id", id=session_id)

        # The approved index set (REA-33 S1): UNIQUE(session_id, revision_no) only.
        indexes = await _sql(
            engine,
            "SELECT indexname FROM pg_indexes WHERE tablename = 'canvas_revisions' ORDER BY 1",
        )
        assert [name for (name,) in indexes] == [
            "canvas_revisions_pkey",
            "uq_canvas_revisions_session_revision_no",
        ]

        await clear_interview_tables(engine)
        await asyncio.to_thread(command.downgrade, config, "0005_context")
        assert await _canvas_objects(engine) == (0, 0, 0, 0)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await clear_interview_tables(engine)


CONSTRAINT_INSERT = (
    "INSERT INTO session_constraints (id, session_id, constraint_id, activated_turn_id, phase)"
    " VALUES (:id, :session_id, :constraint_id, :turn_id, :phase)"
)
TOOL_EXECUTION_INSERT = (
    "INSERT INTO tool_executions (id, session_id, turn_id, turn_attempt, llm_call_id,"
    " iteration, sequence, tool_name, provider_tool_call_id, phase, status, duration_ms,"
    " result_meta)"
    " VALUES (:id, :session_id, :turn_id, :turn_attempt, :llm_call_id, :iteration, :sequence,"
    " :tool_name, 'call_1', :phase, :status, :duration_ms, CAST(:result_meta AS jsonb))"
)
TOOL_STATUSES = (
    "succeeded",
    "unknown_tool",
    "tool_not_allowed_in_phase",
    "invalid_arguments",
    "tool_timeout",
    "tool_failed",
    "tool_budget_exhausted",
    "duplicate_tool_call",
    "unknown_constraint",
    "duplicate_constraint",
    "constraint_limit_reached",
)


def _constraint_row(session_id: uuid.UUID, turn_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "session_id": session_id,
        "constraint_id": "regional-outage",
        "turn_id": turn_id,
        "phase": "deep_dive",
    }
    values.update(overrides)
    return values


def _execution_row(
    session_id: uuid.UUID, turn_id: uuid.UUID, llm_call_id: uuid.UUID, **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "session_id": session_id,
        "turn_id": turn_id,
        "turn_attempt": 1,
        "llm_call_id": llm_call_id,
        "iteration": 1,
        "sequence": 1,
        "tool_name": "add_constraint",
        "phase": "deep_dive",
        "status": "succeeded",
        "duration_ms": 3,
        "result_meta": '{"schema_version": 1, "result_bytes": 10, "truncated": false}',
    }
    values.update(overrides)
    return values


async def _agent_tool_tables(engine: AsyncEngine) -> int:
    [(count,)] = await _sql(
        engine,
        "SELECT count(*) FROM pg_tables"
        " WHERE tablename IN ('session_constraints', 'tool_executions')",
    )
    return int(count)


async def test_0007_agent_tools_tables_and_constraints(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """M05 D11 (REA-63): ``session_constraints`` and ``tool_executions``."""
    config = alembic_config(test_settings)
    session_id = uuid.uuid4()
    turn_id, other_turn = uuid.uuid4(), uuid.uuid4()
    llm_call_id = uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        assert await _agent_tool_tables(engine) == 2
        await _sql(engine, SESSION_INSERT, id=session_id)
        for seq, tid in enumerate((turn_id, other_turn), start=1):
            await _sql(
                engine,
                "INSERT INTO turns (id, session_id, seq, client_turn_id, status, workflow_version)"
                " VALUES (:id, :session_id, :seq, :client_turn_id, 'completed', 'w')",
                id=tid,
                session_id=session_id,
                seq=seq,
                client_turn_id=uuid.uuid4(),
            )
        await _sql(engine, LLM_CALL_INSERT, id=llm_call_id, sha=SHA, meta="{}")

        # --- session_constraints --------------------------------------------------------
        await _sql(engine, CONSTRAINT_INSERT, **_constraint_row(session_id, turn_id))
        [row] = await _sql(engine, "SELECT created_at IS NOT NULL FROM session_constraints")
        assert tuple(row) == (True,)
        await _sql(
            engine,
            CONSTRAINT_INSERT,
            **_constraint_row(session_id, other_turn, constraint_id="viral-traffic-surge"),
        )
        refused_constraints = [
            # UNIQUE(session_id, constraint_id), even from another turn.
            _constraint_row(session_id, other_turn),
            _constraint_row(session_id, turn_id, constraint_id="Bad Id"),
            _constraint_row(session_id, turn_id, constraint_id="a" * 65),
            _constraint_row(session_id, turn_id, constraint_id="x", phase="completed"),
            _constraint_row(session_id, turn_id, constraint_id="y", phase="nowhere"),
            _constraint_row(session_id, uuid.uuid4(), constraint_id="z"),  # unknown turn
            _constraint_row(uuid.uuid4(), turn_id, constraint_id="w"),  # unknown session
        ]
        for params in refused_constraints:
            with pytest.raises(IntegrityError):
                await _sql(engine, CONSTRAINT_INSERT, **params)

        # --- tool_executions ------------------------------------------------------------
        for sequence, status in enumerate(TOOL_STATUSES, start=1):
            await _sql(
                engine,
                TOOL_EXECUTION_INSERT,
                **_execution_row(
                    session_id,
                    turn_id,
                    llm_call_id,
                    sequence=sequence,
                    status=status,
                    duration_ms=None if status != "succeeded" else 3,
                ),
            )
        await _sql(
            engine,
            TOOL_EXECUTION_INSERT,
            **_execution_row(session_id, turn_id, llm_call_id, iteration=4, tool_name="x" * 64),
        )
        refused_executions = [
            {"status": "ok"},
            {"status": "agent_loop_aborted"},  # a turn-level code, not a tool status
            {"iteration": 0},
            {"iteration": 5},
            {"sequence": 0},
            {"turn_attempt": 0},
            {"duration_ms": -1},
            {"tool_name": "x" * 65},
            {"llm_call_id": uuid.uuid4()},  # unknown call
            {"llm_call_id": None},
            {"turn_id": uuid.uuid4()},
        ]
        for overrides in refused_executions:
            params = {**_execution_row(session_id, turn_id, llm_call_id), **overrides}
            with pytest.raises(IntegrityError):
                await _sql(engine, TOOL_EXECUTION_INSERT, **params)

        # The approved index set: primary keys and the unique constraint only.
        indexes = await _sql(
            engine,
            "SELECT indexname FROM pg_indexes"
            " WHERE tablename IN ('session_constraints', 'tool_executions') ORDER BY 1",
        )
        assert [name for (name,) in indexes] == [
            "session_constraints_pkey",
            "tool_executions_pkey",
            "uq_session_constraints_session_constraint",
        ]

        # D11: both tables go with their session (cascade); a tool execution also
        # goes with its turn. A constraint keeps a plain reference to the turn that
        # activated it, so that turn cannot be deleted on its own.
        foreign_keys = await _sql(
            engine,
            "SELECT conname, confdeltype::text FROM pg_constraint WHERE contype = 'f'"
            " AND conrelid IN ('session_constraints'::regclass, 'tool_executions'::regclass)"
            " ORDER BY 1",
        )
        assert [tuple(fk) for fk in foreign_keys] == [
            ("fk_session_constraints_session", "c"),
            ("fk_session_constraints_turn", "a"),
            ("fk_tool_executions_llm_call", "a"),
            ("fk_tool_executions_session", "c"),
            ("fk_tool_executions_turn", "c"),
        ]
        with pytest.raises(IntegrityError):
            await _sql(engine, "DELETE FROM turns WHERE id = :id", id=turn_id)
        await _sql(engine, "DELETE FROM session_constraints")
        await _sql(engine, "DELETE FROM turns WHERE id = :id", id=turn_id)
        assert await _sql(engine, "SELECT 1 FROM tool_executions") == []

        await clear_interview_tables(engine)
        await asyncio.to_thread(command.downgrade, config, "0006_canvas")
        assert await _agent_tool_tables(engine) == 0
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await clear_interview_tables(engine)


async def test_0008_debug_traces_accept_tool_execution(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """M05 T08 (REA-85): ``tool_execution`` is a debug trace kind; the downgrade
    deletes those rows and restores the M03 kind list."""
    config = alembic_config(test_settings)
    session_id = uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        await _sql(engine, SESSION_INSERT, id=session_id)
        await _sql(engine, TRACE_INSERT, **_trace(session_id, kind="tool_execution"))
        await _sql(engine, TRACE_INSERT, **_trace(session_id, kind="prompt_rendered"))
        with pytest.raises(IntegrityError):
            await _sql(engine, TRACE_INSERT, **_trace(session_id, kind="raw_audio"))

        await asyncio.to_thread(command.downgrade, config, "0007_agent_tools")
        kinds = await _sql(engine, "SELECT kind FROM debug_traces")
        assert [kind for (kind,) in kinds] == ["prompt_rendered"]
        with pytest.raises(IntegrityError):
            await _sql(engine, TRACE_INSERT, **_trace(session_id, kind="tool_execution"))
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await clear_interview_tables(engine)


def _guarded_alembic(
    database_url: str, allowed: tuple[str, int], *arguments: str
) -> subprocess.CompletedProcess[str]:
    """``alembic`` in a fresh interpreter, with the outbound guard installed first.

    A subprocess does not inherit this process's socket patches.
    """
    environment = {name: value for name, value in os.environ.items() if not name.startswith("APP_")}
    environment["APP_DATABASE_URL"] = database_url
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = allowed
    return subprocess.run(  # noqa: S603  # fixed arguments, test only
        [sys.executable, "-c", GUARDED_MAIN, host, str(port), "alembic", *arguments],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_alembic_cli_reads_the_url_from_app_settings(
    test_database_url: str, migrated_database: None
) -> None:
    """``alembic`` on the command line uses APP_DATABASE_URL, not alembic.ini."""
    destination = database_destination(test_database_url)
    outputs = []
    for arguments in (["upgrade", "head"], ["current"]):
        result = _guarded_alembic(test_database_url, destination, *arguments)
        assert result.returncode == 0, result.stderr
        outputs.append(result.stdout + result.stderr)
    assert f"{HEAD} (head)" in outputs[-1]
    password = make_url(test_database_url).password
    assert password
    assert all(password not in output for output in outputs)


def test_guarded_alembic_cli_catches_an_outbound_connection(test_database_url: str) -> None:
    """Control: the same bootstrap fails when alembic connects anywhere but the test DB."""
    foreign = make_url(test_database_url).set(host="192.0.2.1")  # TEST-NET-1, never routed
    result = _guarded_alembic(
        foreign.render_as_string(hide_password=False),
        database_destination(test_database_url),
        "current",
    )
    assert result.returncode == 3, result.stdout + result.stderr
    assert "BLOCKED" in result.stderr
    assert "192.0.2.1" in result.stderr


def test_in_process_migration_runs_under_the_guard(test_database_url: str) -> None:
    """Control for ``migrated_database``: guarded() also covers alembic's own event loop."""
    foreign = settings_for(
        make_url(test_database_url).set(host="192.0.2.1").render_as_string(hide_password=False)
    )
    with guarded([database_destination(test_database_url)]) as guard:
        with pytest.raises(OutboundConnectionBlocked):
            command.upgrade(alembic_config(foreign), "head")
        assert [address[0] for address in guard.blocked] == ["192.0.2.1"]
        guard.blocked.clear()
