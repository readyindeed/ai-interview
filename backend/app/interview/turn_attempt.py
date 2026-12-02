"""The bookkeeping of one turn attempt, shared by both interviewers (M01 D6, D8; REA-19).

The M01 baseline and the M02 decision-first workflow run their calls
differently, but record them, report usage and end a failed or cancelled
attempt the same way:

* ``record`` is the gateway's recorder: each attempt's ``llm_calls`` row in its
  own transaction (D6), then the session's totals. The ``usage_updated`` event
  is built only from that committed row (REA-74). If either step fails, the
  attempt gets no event and the gateway logs ``llm_attempt_record_failed``.
* ``usage_events`` returns the events of the rows recorded since the last call.
* ``fail`` marks the attempt ``failed``. If that write fails too, it is logged
  and the caller still sends its terminal ``error`` event; the turn then stays
  ``running`` until the startup sweep. ``cancel`` marks it ``cancelled``. Both
  are shielded from cancellation (``service``).
"""

from dataclasses import dataclass

import structlog

from app.interview import service
from app.interview.events import CallUsage, EventSequencer, UsageUpdated
from app.interview.service import BegunTurn, Sessionmaker
from app.llm.contracts import AttemptRecord
from app.llm.errors import ErrorCode
from app.observability.llm_calls import UsageTotals, record_llm_call, session_usage_totals
from app.observability.models import LlmCall

logger = structlog.stdlib.get_logger(__name__)


@dataclass(frozen=True)
class _RecordedCall:
    row: LlmCall
    session_totals: UsageTotals


def call_usage(row: LlmCall) -> CallUsage:
    return CallUsage(
        llm_call_id=row.id,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cached_input_tokens=row.cached_input_tokens,
        reasoning_tokens=row.reasoning_tokens,
        estimated_cost_usd=None
        if row.estimated_cost_usd is None
        else float(row.estimated_cost_usd),
        ttft_ms=row.ttft_ms,
        latency_ms=row.latency_ms,
    )


class TurnAttempt:
    def __init__(self, sessionmaker: Sessionmaker, begun: BegunTurn) -> None:
        self._sessionmaker = sessionmaker
        self.turn = begun.turn
        self.attempt = begun.turn.attempt_count
        self.events = EventSequencer(begun.turn.id)
        self._recorded: list[_RecordedCall] = []

    async def record(self, attempt_record: AttemptRecord) -> None:
        row = await record_llm_call(self._sessionmaker, attempt_record)
        totals = await session_usage_totals(self._sessionmaker, self.turn.session_id)
        self._recorded.append(_RecordedCall(row, totals))

    def usage_events(self) -> list[UsageUpdated]:
        drained = [
            self.events.usage_updated(call_usage(r.row), r.session_totals) for r in self._recorded
        ]
        self._recorded.clear()
        return drained

    async def fail(self, code: ErrorCode, *, log_event: str) -> None:
        """``CancelledError`` is not caught."""
        try:
            await service.fail_turn(
                self._sessionmaker, turn_id=self.turn.id, attempt=self.attempt, code=code
            )
        except Exception as exc:
            logger.error(log_event, turn_id=str(self.turn.id), error_type=type(exc).__name__)

    async def cancel(self) -> None:
        await service.cancel_turn(self._sessionmaker, turn_id=self.turn.id, attempt=self.attempt)
