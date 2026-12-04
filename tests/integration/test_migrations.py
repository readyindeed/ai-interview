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
from sqlalchemy.exc import IntegrityError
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
        assert await _revision(engine) == ("0005_context",)

        caplog.clear()
        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0005_context",)
        assert "Running upgrade" not in caplog.text  # the second run is a no-op

        await asyncio.to_thread(command.downgrade, config, "base")
        assert await _revision(engine) == ()

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0005_context",)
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
        # (the whole downgrade, 0005_context's step included, is one transaction).
        with pytest.raises(IntegrityError):
            await asyncio.to_thread(command.downgrade, config, "0003_llm_calls")
        assert await _revision(engine) == ("0005_context",)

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
    assert "0005_context (head)" in outputs[-1]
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
