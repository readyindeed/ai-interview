"""One attempt of a decision-first turn, as an event stream (M02 D8, D11; REA-19).

The router calls ``run_turn`` right after Tx1 stored the turn as ``running``. It
runs the turn graph and yields every event, in this order::

    turn_started -> decision_started -> response_started -> message_delta*
                 -> usage_updated* -> turn_completed | error

Failure paths are those of the M01 baseline (``app.interview.baseline``):

* an ``LlmError`` (from a call, or ``decision_invalid`` /
  ``model_capability_missing``) -> the turn is marked ``failed`` with its code,
  then the usage of the calls made so far, then one ``error`` event;
* anything else (a failed commit, a bug) -> ``internal_error``, logged by type
  only, because exception text can quote request content;
* cancellation (Stop or disconnect) -> the turn is marked ``cancelled``
  (shielded), and the ``CancelledError`` or ``GeneratorExit`` propagates. No
  event: the client is gone. Closing the graph run cancels the running node, and
  the gateway records that call as ``cancelled``.

``turn_completed`` comes only after ``commit`` returned: only then is the reply
part of the session (D6).
"""

import asyncio
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from datetime import UTC, datetime

import structlog

from app.interview import service
from app.interview.events import TurnEvent
from app.interview.service import BegunTurn, Sessionmaker
from app.interview.turn_attempt import TurnAttempt
from app.interview.workflow.context import ContextAssembler, FullTranscriptAssembler
from app.interview.workflow.turn_graph import TurnDeps, TurnOutcome, run_graph
from app.llm.contracts import Correlation, ModelConfig
from app.llm.errors import LlmError
from app.llm.gateway import GatewayFactory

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
) -> AsyncGenerator[TurnEvent]:
    """Runs one attempt of a turn that Tx1 already stored as ``running``.

    Consume it inside ``contextlib.aclosing`` so that closing the consumer
    cancels the turn at once. ``assembler`` defaults to the M02 full transcript.
    """
    bookkeeping = TurnAttempt(sessionmaker, begun)
    turn = bookkeeping.turn
    events = bookkeeping.events
    outcome = TurnOutcome()

    async def commit(reply: str) -> uuid.UUID:
        # T03 stub (REA-19): the M01 Tx2. T04 (REA-23) commits the decision and
        # the state changes with it, atomically.
        message = await service.complete_turn(
            sessionmaker, turn_id=turn.id, attempt=bookkeeping.attempt, content=reply
        )
        return message.id

    try:
        # Inside the try: closing the stream at this first event cancels the turn.
        yield events.turn_started(session_id=turn.session_id, attempt=bookkeeping.attempt)
        # In a thread: the first LiteLLM-mode build imports LiteLLM (REA-111).
        gateway = await asyncio.to_thread(
            gateway_factory, provider, model_config, bookkeeping.record
        )
        deps = TurnDeps(
            gateway=gateway,
            assembler=assembler or FullTranscriptAssembler(sessionmaker),
            events=events,
            usage_events=bookkeeping.usage_events,
            commit=commit,
            correlation=Correlation(
                session_id=turn.session_id, turn_id=turn.id, request_id=request_id
            ),
            now=clock(),
            outcome=outcome,
        )
        async with aclosing(run_graph(deps)) as graph_events:
            async for event in graph_events:
                yield event
        if outcome.assistant_message_id is None:
            raise RuntimeError("the turn graph ended without a commit")
    except LlmError as error:
        await bookkeeping.fail(error.code, log_event="turn_failure_write_failed")
        for usage_event in bookkeeping.usage_events():
            yield usage_event
        yield events.error(error.code)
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
    # The commit has returned: only now is the reply part of the session (D6).
    yield events.turn_completed(assistant_message_id=outcome.assistant_message_id)
