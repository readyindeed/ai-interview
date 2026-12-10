"""Persists tool call metadata as ``tool_executions`` rows (M05 D11; REA-85).

One row per requested tool call: executed, rejected (unknown, wrong phase,
invalid arguments, duplicate, over budget) and ignored (a stray call in a step
that offered no tools). ``app.interview.tool_journal`` builds the record and
calls ``record_tool_execution`` right after the call is handled.

**Own transaction.** Each row is written in its own short transaction, never in
the turn's, as ``llm_calls`` (M01 D6), so the rows of a failed or cancelled
attempt stay. A retry is a new attempt: its rows carry the next
``turn_attempt``.

**Metadata only.** A record holds ids, the tool name (truncated to 64
characters by the executor), the phase, the status, the duration and
``ToolResultMeta``: sizes and per-tool counts. ``extra="forbid"`` and integer
fields mean a label, an argument or a result value cannot be stored here.
Arguments and results go only to ``debug_traces`` (kind ``tool_execution``),
and only while debug tracing is on.

**Log line.** ``tool_executed`` is logged once per call, after the write,
with the ids, name, status, duration, iteration and sequence, and
``recorded``: whether the row was written. Never arguments or results.

**Failure.** A failing write raises here, after the log line; the journal
catches and logs it, so it never changes the turn.
"""

import uuid
from dataclasses import dataclass
from typing import Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.observability.models import ToolExecution

logger = structlog.stdlib.get_logger(__name__)

type Sessionmaker = async_sessionmaker[AsyncSession]

type Count = int | None


class ToolResultMeta(BaseModel):
    """``tool_executions.result_meta``: sizes and counts, never values (schema 1).

    ``result_bytes`` is the UTF-8 size of the result text the model saw; 0 for an
    ignored call, which gets no result message. The counts are those of
    ``app.interview.tools.result_meta``; a count a tool does not report is
    left out of the stored JSON.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    result_bytes: int = Field(ge=0)
    truncated: bool
    # estimate_capacity
    fields_computed: Count = Field(default=None, ge=0)
    missing_inputs: Count = Field(default=None, ge=0)
    # inspect_canvas
    node_count: Count = Field(default=None, ge=0)
    edge_count: Count = Field(default=None, ge=0)
    cycles_returned: Count = Field(default=None, ge=0)
    paths_returned: Count = Field(default=None, ge=0)
    disconnected_nodes_returned: Count = Field(default=None, ge=0)
    components_returned: Count = Field(default=None, ge=0)
    dependencies_returned: Count = Field(default=None, ge=0)
    labels_returned: Count = Field(default=None, ge=0)
    # add_constraint
    constraints_staged: Count = Field(default=None, ge=0)


@dataclass(frozen=True)
class ToolExecutionRecord:
    """One ``tool_executions`` row before it is written."""

    session_id: uuid.UUID
    turn_id: uuid.UUID
    turn_attempt: int
    # The decision step that asked for the call.
    llm_call_id: uuid.UUID
    # The decision step's number in the attempt: 1-3 for tool iterations, up to
    # 4 for calls the finalization ignored (decided 2026-12-10, REA-85).
    iteration: int
    # 1, 2, ... in the attempt, across its steps.
    sequence: int
    tool_name: str
    provider_tool_call_id: str
    phase: str
    # ``succeeded`` or a ``ToolErrorCode`` value.
    status: str
    # ``None`` when the tool did not run.
    duration_ms: int | None
    result_meta: ToolResultMeta


def _row(record: ToolExecutionRecord) -> ToolExecution:
    return ToolExecution(
        id=uuid.uuid4(),
        session_id=record.session_id,
        turn_id=record.turn_id,
        turn_attempt=record.turn_attempt,
        llm_call_id=record.llm_call_id,
        iteration=record.iteration,
        sequence=record.sequence,
        tool_name=record.tool_name,
        provider_tool_call_id=record.provider_tool_call_id,
        phase=record.phase,
        status=record.status,
        duration_ms=record.duration_ms,
        result_meta=record.result_meta.model_dump(mode="json", exclude_none=True),
    )


async def record_tool_execution(sessionmaker: Sessionmaker, record: ToolExecutionRecord) -> None:
    """Writes one row in its own transaction, then logs ``tool_executed``.

    Raises what the write raised, after the log line.
    """
    recorded = False
    try:
        async with sessionmaker() as db, db.begin():
            db.add(_row(record))
        recorded = True
    finally:
        logger.info(
            "tool_executed",
            session_id=str(record.session_id),
            turn_id=str(record.turn_id),
            turn_attempt=record.turn_attempt,
            llm_call_id=str(record.llm_call_id),
            tool_name=record.tool_name,
            status=record.status,
            duration_ms=record.duration_ms,
            iteration=record.iteration,
            sequence=record.sequence,
            recorded=recorded,
        )
