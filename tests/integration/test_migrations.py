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

HEAD = "0010_phase_active_time"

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
        # A foreign key since 0009_reports: a trace names a real job or none.
        "report_job_id": None,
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


JOB_INSERT = (
    "INSERT INTO report_jobs (id, session_id, status, strategy, thread_id, attempt, provider,"
    " quality_model, workflow_version, prompt_versions, rubric_version, evidence_snapshot,"
    " evidence_schema_version, progress)"
    " VALUES (:id, :session_id, :status, :strategy, :thread_id, :attempt, 'openai', 'm',"
    " 'report@1', '{}', 1, '{}', 'evidence.v1', '{}')"
)
REPORT_INSERT = (
    "INSERT INTO feedback_reports (id, job_id, session_id, overall_score, overall_reason,"
    " evaluated_weight_ratio, phase_scores, synthesis, coverage, schema_version, app_version)"
    " VALUES (:id, :job_id, :session_id, :score, :reason, :ratio, '{}', '{}', '{}',"
    " 'report.v1', '0')"
)
CRITERION_INSERT = (
    "INSERT INTO criterion_results (id, report_id, criterion_id, phase, status, score, weight,"
    " rationale, evidence_refs, llm_call_id)"
    " VALUES (:id, :report_id, :criterion_id, :phase, :status, :score, :weight, 'r', '[]',"
    " :llm_call_id)"
)


def _job(session_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    job_id = uuid.uuid4()
    values: dict[str, Any] = {
        "id": job_id,
        "session_id": session_id,
        "status": "pending",
        "strategy": "parallel",
        "thread_id": f"report:{job_id}",
        "attempt": 1,
    }
    return {**values, **overrides}


def _report(job_id: uuid.UUID, session_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "job_id": job_id,
        "session_id": session_id,
        "score": 55.56,
        "reason": None,
        "ratio": 0.6429,
    }
    return {**values, **overrides}


def _criterion(report_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "report_id": report_id,
        "criterion_id": "capacity",
        "phase": "capacity_estimation",
        "status": "scored",
        "score": 3,
        "weight": 2,
        "llm_call_id": None,
    }
    return {**values, **overrides}


async def test_0009_reports_tables_and_constraints(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """M06 D6, D7, A1 (REA-37)."""
    config = alembic_config(test_settings)
    first, second, third = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    call_id = uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        for session_id in (first, second, third):
            await _sql(engine, SESSION_INSERT, id=session_id)
        await _sql(engine, LLM_CALL_INSERT, id=call_id, sha=SHA, meta=None)

        # --- report_jobs: one open job per session (D7) -----------------------------------
        for status in ("pending", "running", "interrupted", "failed"):
            await _sql(engine, JOB_INSERT, **_job(first, status=status))
            with pytest.raises(IntegrityError, match="uq_report_jobs_open"):
                await _sql(engine, JOB_INSERT, **_job(first))
            await _sql(engine, "DELETE FROM report_jobs")
        job = _job(first, status="completed")
        await _sql(engine, JOB_INSERT, **job)
        await _sql(engine, JOB_INSERT, **_job(first))  # a completed job is not open
        other_job = _job(second)
        await _sql(engine, JOB_INSERT, **other_job)  # another session has its own
        for params in (
            _job(third, status="discarded"),
            _job(third, strategy="other"),
            _job(third, attempt=0),
            _job(uuid.uuid4()),
        ):
            with pytest.raises(IntegrityError):
                await _sql(engine, JOB_INSERT, **params)

        # --- feedback_reports -------------------------------------------------------------
        for params in (
            _report(job["id"], first, score=None),  # no score needs a reason
            _report(job["id"], first, reason="insufficient_evidence"),  # a score has none
            _report(job["id"], first, score=None, reason="because"),
            _report(job["id"], first, score=100.5),
            _report(job["id"], first, score=-1),
            _report(job["id"], first, ratio=1.5),
            _report(uuid.uuid4(), first),
            _report(job["id"], uuid.uuid4()),
        ):
            with pytest.raises(IntegrityError):
                await _sql(engine, REPORT_INSERT, **params)
        report = _report(job["id"], first)
        await _sql(engine, REPORT_INSERT, **report)
        for params in (_report(other_job["id"], first), _report(job["id"], second)):
            with pytest.raises(IntegrityError):  # UNIQUE session_id, UNIQUE job_id
                await _sql(engine, REPORT_INSERT, **params)
        await _sql(
            engine,
            REPORT_INSERT,
            **_report(other_job["id"], second, score=None, reason="insufficient_evidence"),
        )

        # --- criterion_results ------------------------------------------------------------
        await _sql(engine, CRITERION_INSERT, **_criterion(report["id"], llm_call_id=call_id))
        for index, status in enumerate(("not_addressed", "insufficient_evidence")):
            await _sql(
                engine,
                CRITERION_INSERT,
                **_criterion(report["id"], criterion_id=f"c{index}", status=status, score=None),
            )
        refused: list[dict[str, Any]] = [
            {},  # UNIQUE(report_id, criterion_id)
            {"criterion_id": "x", "score": None},
            {"criterion_id": "x", "score": 5},
            {"criterion_id": "x", "score": -1},
            {"criterion_id": "x", "status": "not_addressed"},
            {"criterion_id": "x", "status": "insufficient_evidence"},
            {"criterion_id": "x", "status": "other", "score": None},
            {"criterion_id": "x", "phase": "completed"},
            {"criterion_id": "x", "weight": 0},
            {"criterion_id": "x", "weight": 6},
            {"criterion_id": "x", "llm_call_id": uuid.uuid4()},
            {"criterion_id": "x", "report_id": uuid.uuid4()},
        ]
        for overrides in refused:
            with pytest.raises(IntegrityError):
                await _sql(engine, CRITERION_INSERT, **{**_criterion(report["id"]), **overrides})

        # --- the new foreign keys ---------------------------------------------------------
        await _sql(engine, TRACE_INSERT, **_trace(first))
        for statement in (
            "UPDATE llm_calls SET report_job_id = :id",
            "UPDATE debug_traces SET report_job_id = :id",
        ):
            with pytest.raises(IntegrityError):
                await _sql(engine, statement, id=uuid.uuid4())
            await _sql(engine, statement, id=job["id"])

        # Deleting a session removes its jobs, report, results and traces (A22).
        await _sql(engine, "UPDATE llm_calls SET report_job_id = NULL")
        await _sql(engine, "DELETE FROM interview_sessions WHERE id = :id", id=first)
        [counts] = await _sql(
            engine,
            "SELECT (SELECT count(*) FROM report_jobs), (SELECT count(*) FROM feedback_reports),"
            " (SELECT count(*) FROM criterion_results), (SELECT count(*) FROM debug_traces)",
        )
        assert tuple(counts) == (1, 1, 0, 0)  # only the second session's job and report

        # Downgrade with data, then upgrade again: a job id left on a trace would
        # point at nothing and stop the second upgrade.
        await _sql(engine, TRACE_INSERT, **_trace(second, report_job_id=other_job["id"]))
        await asyncio.to_thread(command.downgrade, config, "0008_tool_execution_trace")
        [(tables, columns)] = await _sql(
            engine,
            "SELECT (SELECT count(*) FROM pg_tables WHERE tablename IN"
            " ('report_jobs', 'feedback_reports', 'criterion_results')),"
            " (SELECT count(*) FROM information_schema.columns"
            " WHERE table_name = 'llm_calls' AND column_name = 'report_job_id')",
        )
        assert (tables, columns) == (0, 0)
        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == (HEAD,)
        assert len(await _sql(engine, "SELECT 1 FROM debug_traces")) == 1
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await clear_interview_tables(engine)


TRANSITION_INSERT = (
    "INSERT INTO phase_transitions (id, session_id, from_phase, to_phase, exit_reason,"
    " unmet_item_ids, coverage_snapshot)"
    " VALUES (:id, :session_id, :from_phase, 'completed', 'early_finish', '[]', '{}')"
)


async def test_0010_phase_active_time_column_and_check(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """REA-144: ``phase_transitions.active_ms`` is nullable, never negative, and
    rows written before the migration stay ``NULL`` (no backfill)."""
    config = alembic_config(test_settings)
    session_id = uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        await asyncio.to_thread(command.downgrade, config, "0009_reports")
        await _sql(engine, SESSION_INSERT, id=session_id)
        await _sql(
            engine,
            TRANSITION_INSERT,
            id=uuid.uuid4(),
            session_id=session_id,
            from_phase="deep_dive",
        )

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _sql(engine, "SELECT active_ms FROM phase_transitions") == [(None,)]
        await _sql(
            engine,
            "UPDATE phase_transitions SET active_ms = 0 WHERE session_id = :id",
            id=session_id,
        )
        await _sql(
            engine,
            "UPDATE phase_transitions SET active_ms = 5400000 WHERE session_id = :id",
            id=session_id,
        )
        with pytest.raises(IntegrityError, match="ck_phase_transitions_active_ms"):
            await _sql(
                engine,
                "UPDATE phase_transitions SET active_ms = -1 WHERE session_id = :id",
                id=session_id,
            )

        # Downgrade drops the column and keeps the rows.
        await asyncio.to_thread(command.downgrade, config, "0009_reports")
        columns = await _sql(
            engine,
            "SELECT count(*) FROM information_schema.columns"
            " WHERE table_name = 'phase_transitions' AND column_name = 'active_ms'",
        )
        assert columns == [(0,)]
        assert len(await _sql(engine, "SELECT 1 FROM phase_transitions")) == 1
        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == (HEAD,)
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
