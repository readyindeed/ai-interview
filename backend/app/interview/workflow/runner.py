"""One attempt of a decision-first turn, as an event stream (M02 D8, D11; REA-19).

The router calls ``run_turn`` right after Tx1 stored the turn as ``running``. It
runs the turn graph and yields every event, in this order::

    turn_started -> decision_started -> response_started -> message_delta*
                 -> usage_updated* -> phase_changed? -> session_state -> turn_completed
                 (or, on failure, ... -> usage_updated* -> error)

Failure paths are those of the M01 baseline (``app.interview.baseline``):

* an ``LlmError`` (from a call, or ``decision_invalid`` /
  ``model_capability_missing``) -> the turn is marked ``failed`` with its code,
  then the usage of the calls made so far, then one ``error`` event;
* a lost compare-and-set in the commit (the session changed since Tx1, D7) ->
  the turn is marked ``failed`` with ``state_conflict`` (retryable), then one
  ``error`` event;
* anything else (a failed commit, a bug) -> ``internal_error``, logged by type
  only, because exception text can quote request content;
* cancellation (Stop or disconnect) -> the turn is marked ``cancelled``
  (shielded), and the ``CancelledError`` or ``GeneratorExit`` propagates. No
  event: the client is gone. Closing the graph run cancels the running node, and
  the gateway records that call as ``cancelled``.

``phase_changed``, ``session_state`` and ``turn_completed`` come only after the
commit transaction returned: only then are the reply and its state effects part
of the session (D6, D11). The event sequencer refuses them before
``mark_committed``, so a misplaced emit fails loudly instead of announcing state
that a rollback could still undo.
"""

import asyncio
import functools
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from datetime import UTC, datetime

import structlog

from app.interview import service, turn_commit
from app.interview.domain.decision import TurnDecisionRecord
from app.interview.events import TurnErrorCode, TurnEvent
from app.interview.service import BegunTurn, InterviewError, Sessionmaker
from app.interview.tool_journal import ToolJournal
from app.interview.tools.contracts import StagedEffects
from app.interview.turn_attempt import TurnAttempt
from app.interview.turn_commit import CommittedTurn
from app.interview.workflow.context import ContextAssembler
from app.interview.workflow.packing import SummarizedContextAssembler
from app.interview.workflow.turn_graph import TurnDeps, TurnOutcome, run_graph
from app.llm.contracts import Correlation, ModelConfig
from app.llm.errors import LlmError
from app.llm.gateway import GatewayFactory
from app.observability.debug_traces import DebugTraceWriter, DebugTracing
from app.observability.tool_executions import record_tool_execution

logger = structlog.stdlib.get_logger(__name__)

WORKFLOW_VERSION = service.DECISION_FIRST_WORKFLOW_VERSION


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def run_turn(
    sessionmaker: Sessionmaker,
    *,
    gateway_factory: GatewayFactory,
    provider: str,
    model_config: ModelConfig,
    begun: BegunTurn,
    request_id: str | None = None,
    assembler: ContextAssembler | None = None,
    clock: Callable[[], datetime] = _utc_now,
    outcome: TurnOutcome | None = None,
    debug_tracing: DebugTracing | None = None,
) -> AsyncGenerator[TurnEvent]:
    """Runs one attempt of a turn that Tx1 already stored as ``running``.

    Consume it inside ``contextlib.aclosing`` so that closing the consumer
    cancels the turn at once. ``assembler`` defaults to the M03 one: the turn's
    inputs and the completed phases' summaries (``SummarizedContextAssembler``).
    ``outcome`` lets a caller (the eval runner) read the guarded decision after
    the turn, also when it failed; the API passes none.

    ``debug_tracing`` (M03 D11) is read **once**, here, before anything else:
    when it is on, this attempt gets one ``DebugTraceWriter`` that the gateway,
    the assembler and the nodes share; when it is off, or ``None`` (the eval
    runners), nothing is traced. Switching it later affects the next attempt.

    Every tool call of the attempt is recorded in ``tool_executions``
    (``ToolJournal``, M05 D11), with the same trace writer for its
    ``tool_execution`` traces.
    """
    bookkeeping = TurnAttempt(sessionmaker, begun)
    turn = bookkeeping.turn
    events = bookkeeping.events
    outcome = outcome if outcome is not None else TurnOutcome()
    trace = (
        DebugTraceWriter(
            sessionmaker,
            session_id=turn.session_id,
            turn_id=turn.id,
            # Per attempt, for the traces only (decision S1 on REA-46).
            execution_id=uuid.uuid4(),
        )
        if debug_tracing is not None and debug_tracing.enabled
        else None
    )

    async def commit(
        reply: str, record: TurnDecisionRecord, staged: StagedEffects
    ) -> CommittedTurn:
        # Compared against the version Tx1 saw (D7); the commit time is read now,
        # after the response, from the same clock as the lifecycle calls.
        return await turn_commit.commit_turn(
            sessionmaker,
            turn_id=turn.id,
            attempt=bookkeeping.attempt,
            expected_state_version=begun.state_version,
            reply=reply,
            record=record,
            staged=staged,
            now=clock(),
        )

    try:
        # Inside the try: closing the stream at this first event cancels the turn.
        yield events.turn_started(session_id=turn.session_id, attempt=bookkeeping.attempt)
        # In a thread: the first LiteLLM-mode build imports LiteLLM (REA-111).
        gateway = await asyncio.to_thread(
            gateway_factory,
            provider,
            model_config,
            bookkeeping.record,
            trace.llm_attempt if trace is not None else None,
        )
        correlation = Correlation(
            session_id=turn.session_id, turn_id=turn.id, request_id=request_id
        )
        deps = TurnDeps(
            gateway=gateway,
            assembler=assembler
            or SummarizedContextAssembler(sessionmaker, gateway, correlation, trace=trace),
            events=events,
            usage_events=bookkeeping.usage_events,
            commit=commit,
            correlation=correlation,
            now=clock(),
            outcome=outcome,
            attempt=bookkeeping.attempt,
            trace=trace,
            journal=ToolJournal(
                functools.partial(record_tool_execution, sessionmaker),
                session_id=turn.session_id,
                turn_id=turn.id,
                attempt=bookkeeping.attempt,
                trace=trace,
            ),
        )
        async with aclosing(run_graph(deps)) as graph_events:
            async for event in graph_events:
                yield event
        if outcome.committed is None:
            raise RuntimeError("the turn graph ended without a commit")
    except LlmError as error:
        await bookkeeping.fail(error.code, log_event="turn_failure_write_failed")
        for usage_event in bookkeeping.usage_events():
            yield usage_event
        yield events.error(error.code)
        return
    except InterviewError as error:
        if error.code != "state_conflict":
            # turn_not_running: another writer ended this attempt; not the user's doing.
            logger.error("turn_commit_refused", turn_id=str(turn.id), code=error.code)
        code: TurnErrorCode = (
            "state_conflict" if error.code == "state_conflict" else "internal_error"
        )
        await bookkeeping.fail(code, log_event="turn_failure_write_failed")
        for usage_event in bookkeeping.usage_events():
            yield usage_event
        yield events.error(code)
        return
    except asyncio.CancelledError, GeneratorExit:
        await bookkeeping.cancel()
        raise
    except Exception as exc:
        # The type only: exception text can quote prompts or provider output.
        logger.error("turn_failed", turn_id=str(turn.id), error_type=type(exc).__name__)
        await bookkeeping.fail("internal_error", log_event="turn_failure_write_failed")
        for usage_event in bookkeeping.usage_events():
            yield usage_event
        yield events.error("internal_error")
        return
    # The commit has returned: only now are the reply and its state part of the
    # session (D6), and only now may they be announced (D11).
    committed = outcome.committed
    events.mark_committed()
    if (change := committed.phase_change) is not None:
        yield events.phase_changed(
            from_phase=change.from_phase,
            to_phase=change.to_phase,
            exit_reason=change.exit_reason,
            unmet_count=change.unmet_count,
        )
    yield events.session_state(committed.state)
    yield events.turn_completed(
        assistant_message_id=committed.assistant_message_id,
        state_version=committed.state_version,
    )
