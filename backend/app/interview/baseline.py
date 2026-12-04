"""The M01 single-pass baseline interviewer (D16). A development experiment, not
the final interviewer: M02 replaces it with the decision/response workflow.

One turn attempt, as ``run_turn`` performs it:

1. ``turn_started``.
2. Build the context: system prompt + ``InterviewProjection`` (problem,
   knowledge) in the system message, then the history (D6): completed turns and
   the current candidate message. Candidate text only ever goes in ``user``
   messages, never into the system message.
3. Context fit check through the gateway (``context_too_large`` if it cannot fit).
4. Stream the reply through the gateway; each ``TextDelta`` becomes a
   ``message_delta`` at once.
5. ``usage_updated`` for every attempt the gateway recorded (retries included),
   after the stream and before the terminal event, so the D8 order holds even
   when a retried attempt was recorded before the first delta. The recorder
   writes each attempt's ``llm_calls`` row in its own transaction and reads the
   session totals right after; the event is built only from that committed row
   (REA-74). If either step fails, the attempt gets no event and the gateway
   logs ``llm_attempt_record_failed``; a row that did commit stays, and the
   next totals (event or ``GET``) include it.
6. Tx2 (``complete_turn``), and only after it returns, ``turn_completed``.

Failure paths:

* an ``LlmError`` -> ``fail_turn(code)``, then one ``error`` event with the D10
  mapping. The partial reply is discarded.
* anything else (a failed commit, a bug) -> ``internal_error``, logged by type
  only, because exception text can quote request content.
* cancellation (Stop or disconnect) -> ``cancel_turn`` (shielded), then the
  ``CancelledError`` (or ``GeneratorExit``) propagates. No event: the client is
  gone.

The status write comes before the ``error`` event, so a client that retries
right after reading it finds the turn already ``failed``. If that write fails
too, it is logged and the ``error`` event is still sent: a stream that started
always ends with exactly one terminal event. The turn then stays ``running``
until the startup sweep marks it ``failed``.

The whole body, ``turn_started`` included, is inside the ``try``: closing the
stream at any ``yield`` cancels the turn.
"""

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from functools import cache
from pathlib import Path
from typing import Literal

import structlog

from app.content.projection import InterviewProjection
from app.content.prompts import default_registry
from app.interview import service
from app.interview.events import TurnEvent
from app.interview.service import BegunTurn, HistoryMessage, Sessionmaker
from app.interview.turn_attempt import TurnAttempt
from app.llm.contracts import ChatMessage, Correlation, ModelConfig, PromptRef
from app.llm.contracts import TextDelta as LlmTextDelta
from app.llm.errors import ErrorCode, LlmError
from app.llm.gateway import GatewayFactory

logger = structlog.stdlib.get_logger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "baseline" / "interviewer.v1.md"
TASK: Literal["baseline_response"] = "baseline_response"
MAX_OUTPUT_TOKENS = 1024
WORKFLOW_VERSION = service.WORKFLOW_VERSION


@cache
def prompt_ref() -> PromptRef:
    """The manifest's ``baseline_response`` task (M03 A2): ``baseline_response@1``.

    M01 rows recorded ``baseline/interviewer`` version ``1``; they keep it.
    """
    source = default_registry().source(TASK)
    return PromptRef(
        prompt_id=source.prompt_id,
        prompt_version=source.prompt_version,
        prompt_sha256=source.sha256,
    )


@cache
def system_prompt() -> str:
    """The prompt file, read once per process (plain file read, D16)."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_messages(
    projection: InterviewProjection, history: Sequence[HistoryMessage]
) -> list[ChatMessage]:
    """System message (prompt + scenario), then the history in order.

    The scenario is trusted, versioned content and belongs in the system message;
    the candidate's text is untrusted and stays in ``user`` messages.
    """
    system = (
        f"{system_prompt().rstrip()}\n\n"
        f"# Scenario: {projection.title}\n\n"
        f"## Problem\n\n{projection.problem_markdown.strip()}\n\n"
        f"## Interviewer knowledge\n\n{projection.knowledge_markdown.strip()}\n"
    )
    messages = [ChatMessage(role="system", content=system)]
    for item in history:
        role: Literal["user", "assistant"] = "user" if item.role == "candidate" else "assistant"
        messages.append(ChatMessage(role=role, content=item.content))
    return messages


async def run_turn(
    sessionmaker: Sessionmaker,
    *,
    gateway_factory: GatewayFactory,
    provider: str,
    model_config: ModelConfig,
    begun: BegunTurn,
    request_id: str | None = None,
) -> AsyncGenerator[TurnEvent]:
    """Runs one attempt of a turn that Tx1 (``begin_turn`` / ``begin_retry``)
    already stored as ``running``, and yields its events.

    Consume it inside ``contextlib.aclosing`` so that closing the consumer
    cancels the turn at once.
    """
    bookkeeping = TurnAttempt(sessionmaker, begun)
    turn = bookkeeping.turn
    attempt = bookkeeping.attempt
    events = bookkeeping.events
    record = bookkeeping.record
    usage_events = bookkeeping.usage_events

    async def record_failure(code: ErrorCode) -> None:
        await bookkeeping.fail(code, log_event="baseline_failure_write_failed")

    try:
        # Inside the try: a consumer that closes the stream while this first
        # event is being sent must still cancel the turn (REA-66 review).
        yield events.turn_started(session_id=turn.session_id, attempt=attempt)
        snapshot = await service.load_snapshot(sessionmaker, turn.session_id)
        history = await service.load_history(sessionmaker, turn_id=turn.id)
        # In a thread: the first LiteLLM-mode build imports LiteLLM (over a second),
        # which would stall every other request on the event loop (REA-111).
        # The M01 baseline (eval-only since M02) is never debug-traced.
        gateway = await asyncio.to_thread(gateway_factory, provider, model_config, record, None)
        request = gateway.build_request(
            task=TASK,
            messages=build_messages(InterviewProjection.from_snapshot(snapshot), history),
            prompt_ref=prompt_ref(),
            correlation=Correlation(
                session_id=turn.session_id, turn_id=turn.id, request_id=request_id
            ),
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
        await gateway.check_context_fit(request)

        parts: list[str] = []
        async with aclosing(gateway.stream(request)) as stream:
            async for event in stream:
                if isinstance(event, LlmTextDelta):
                    parts.append(event.text)
                    yield events.message_delta(event.text)
        for usage_event in usage_events():
            yield usage_event

        reply = "".join(parts)
        if not reply.strip():
            # Nothing to commit; the user can retry. Not a D10 provider code.
            logger.warning("baseline_empty_reply", turn_id=str(turn.id))
            await record_failure("internal_error")
            yield events.error("internal_error")
            return
        completed = await service.complete_turn(
            sessionmaker,
            turn_id=turn.id,
            attempt=attempt,
            expected_state_version=begun.state_version,
            content=reply,
        )
    except LlmError as error:
        await record_failure(error.code)
        for usage_event in usage_events():
            yield usage_event
        yield events.error(error.code)
        return
    except asyncio.CancelledError, GeneratorExit:
        await bookkeeping.cancel()
        raise
    except Exception as exc:
        # The type only: exception text can quote prompts or provider output.
        logger.error("baseline_turn_failed", turn_id=str(turn.id), error_type=type(exc).__name__)
        await record_failure("internal_error")
        for usage_event in usage_events():
            yield usage_event
        yield events.error("internal_error")
        return
    # Tx2 has committed: only now is the reply part of the session (D6).
    events.mark_committed()
    yield events.turn_completed(
        assistant_message_id=completed.assistant.id, state_version=completed.state_version
    )
