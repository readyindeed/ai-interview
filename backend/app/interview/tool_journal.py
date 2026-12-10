"""The record of every tool call of one turn attempt (M05 D11; REA-85).

The turn graph hands each requested call to ``ToolJournal.handled`` right after
it is handled: executed and rejected calls from ``execute_tools`` (through the
executor's ``on_handled``), and stray calls of a step that offered no tools
from ``decide`` and ``finalize``. For each call the journal:

1. numbers it: ``sequence`` 1, 2, ... across the attempt's steps;
2. writes its ``tool_executions`` row through the recorder
   (``app.observability.tool_executions.record_tool_execution``), in its own
   transaction. The write is **shielded**: a Stop or disconnect that arrives
   while it runs cancels the turn, not the write. A failing write is logged
   (``tool_execution_record_failed``, the error type only: the text could
   quote a value) and never raises, so it changes neither the loop nor the
   turn's outcome;
3. with debug tracing on, writes one ``debug_traces`` row of kind
   ``tool_execution``: the raw arguments and the result text the model saw
   (``None`` for an ignored call, which gets none), redacted by the trace
   writer like every other trace, linked by ``llm_call_id`` and ``turn_id``.

Debug tracing is decided once per attempt (``runner.run_turn``): the journal
gets the attempt's writer or ``None``, so toggling it mid-turn changes nothing
until the next attempt, and it never adds an LLM call.

A call that has not been handled when the turn is cancelled (a tool cancelled
mid-run, or later calls of the same step) gets no row: there is no
``cancelled`` status (decided 2026-12-10, REA-85). The V1 tools take
milliseconds, so the window is small.
"""

import asyncio
import contextlib
import functools
import uuid
from collections.abc import Awaitable, Callable

import structlog

from app.interview.domain.phases import Phase
from app.interview.tools.executor import RequestedCall, ToolCallOutcome
from app.observability.debug_traces import DebugTraceWriter
from app.observability.tool_executions import ToolExecutionRecord, ToolResultMeta

logger = structlog.stdlib.get_logger(__name__)

type ToolRecorder = Callable[[ToolExecutionRecord], Awaitable[None]]

# Writes that may outlive a cancelled caller; held so they are not collected early.
_pending_writes: set[asyncio.Task[None]] = set()


class ToolJournal:
    """One turn attempt's tool call records; see the module docstring."""

    def __init__(
        self,
        recorder: ToolRecorder,
        *,
        session_id: uuid.UUID,
        turn_id: uuid.UUID,
        attempt: int,
        trace: DebugTraceWriter | None,
    ) -> None:
        self._recorder = recorder
        self._session_id = session_id
        self._turn_id = turn_id
        self._attempt = attempt
        self._trace = trace
        self._sequence = 0

    async def handled(
        self,
        call: RequestedCall,
        outcome: ToolCallOutcome,
        result_text: str | None,
        *,
        llm_call_id: uuid.UUID,
        iteration: int,
        phase: Phase,
    ) -> None:
        """Records one handled call. Never raises, except ``CancelledError``."""
        self._sequence += 1
        try:
            record = self._record(call, outcome, llm_call_id, iteration, phase)
        except ValueError as exc:
            # Counts that do not fit ``ToolResultMeta``: a bug, never the turn's problem.
            _log_failed(self._session_id, self._turn_id, self._attempt, self._sequence, exc)
            return
        await self._write(record)
        if self._trace is not None:
            await self._trace.write(
                "tool_execution",
                {
                    "tool_name": call.name,
                    "provider_tool_call_id": call.id,
                    "iteration": iteration,
                    "sequence": record.sequence,
                    "phase": record.phase,
                    "status": record.status,
                    "arguments_raw": call.arguments_raw,
                    "result": result_text,
                },
                llm_call_id=llm_call_id,
            )

    def _record(
        self,
        call: RequestedCall,
        outcome: ToolCallOutcome,
        llm_call_id: uuid.UUID,
        iteration: int,
        phase: Phase,
    ) -> ToolExecutionRecord:
        meta = ToolResultMeta.model_validate(
            {"result_bytes": outcome.result_bytes, "truncated": outcome.truncated, **outcome.counts}
        )
        return ToolExecutionRecord(
            session_id=self._session_id,
            turn_id=self._turn_id,
            turn_attempt=self._attempt,
            llm_call_id=llm_call_id,
            iteration=iteration,
            sequence=self._sequence,
            tool_name=outcome.tool_name,
            provider_tool_call_id=call.id,
            phase=phase.value,
            status=str(outcome.status),
            duration_ms=None if outcome.duration_ms is None else round(outcome.duration_ms),
            result_meta=meta,
        )

    async def _write(self, record: ToolExecutionRecord) -> None:
        # Its own task, shielded: if the caller is cancelled while waiting, the
        # write goes on alone, and ``_write_done`` logs a failure either way.
        task = asyncio.ensure_future(self._recorder(record))
        _pending_writes.add(task)
        task.add_done_callback(functools.partial(_write_done, record=record))
        with contextlib.suppress(Exception):  # logged by ``_write_done``
            await asyncio.shield(task)


def _write_done(task: asyncio.Task[None], *, record: ToolExecutionRecord) -> None:
    _pending_writes.discard(task)
    if task.cancelled():
        return
    if (exc := task.exception()) is not None:
        _log_failed(record.session_id, record.turn_id, record.turn_attempt, record.sequence, exc)


def _log_failed(
    session_id: uuid.UUID, turn_id: uuid.UUID, attempt: int, sequence: int, exc: BaseException
) -> None:
    # The type only: the error text could quote a value.
    logger.warning(
        "tool_execution_record_failed",
        session_id=str(session_id),
        turn_id=str(turn_id),
        turn_attempt=attempt,
        sequence=sequence,
        error_type=type(exc).__name__,
    )
