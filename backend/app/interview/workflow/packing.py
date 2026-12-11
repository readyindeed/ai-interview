"""The context of a decision-first turn: summaries, packs and budgets (REA-31).

M03 D1, D4, D5, D10, D13 and A5.

One turn, in order (D5):

1. Tx1 has stored the candidate message (``service.begin_turn``).
2. ``SummarizedContextAssembler.assemble`` (the turn graph's ``assemble_context``
   node) reads the turn's inputs, then makes the summary of every completed
   phase that has none (``ensure_phase_summaries``): normally one, on the first
   turn of a new phase, and no call at all otherwise.
3. ``prepare_decision`` builds the decision pack (``DECISION_POLICY``), fits it
   to the decision budget of the session's model (``fit_for_gateway``: the D8
   budget, the D10 compression order) and renders it.
4. ``prepare_response`` does the same for the response pack
   (``RESPONSE_POLICY``) with the approved action.

**Why the summaries live in the assembler.** They are the only part of a
turn's context that needs a model call, and D5 puts that call before the
decision. Every other step is local and deterministic, so the packs are built
when each call is prepared, from the same ``TurnContext``.

**The canvas (M04 D12; REA-75).** Before a call is fitted, its canvas item is
sized: when the policy shows the full projection (``canvas_view_for``),
``fit_canvas_projection`` counts the projection alone, as one system message,
with the call's model, and walks ``CANVAS_DEGRADE_ORDER`` until it is within
``CANVAS_TOKEN_TARGET``: ``full``, then ``no_descriptions``, then
``labels_only``, which is sent whatever its size. A smaller level is a
``canvas_projection_degraded`` event in the call's ``context_meta`` and a log
line (levels and counts only). The decision and the response size it
separately: each task may use another model, so another count. Then the D10
compression runs as before; the canvas is P1, so it never shortens it.

**Coverage evidence (A5).** ``PreparedCall.evidence_message_ids`` are the ids of
the ``<candidate_message>`` elements of the decision pack as sent: a current-
phase candidate message that P2 compression replaced by the elision marker is
missing from it, so the guard refuses it as evidence for this turn. The marker
is an ``assistant`` item, never candidate text.

**Telemetry (D13).** Each prepared call carries its ``ContextMeta`` as JSON;
the gateway copies it into every attempt row. ``context_assembled`` and
``context_compressed`` are logged with the turn's ids (``log_ids``).

**Debug traces (M03 D11, REA-46).** With tracing on, each prepared call writes
``context_assembly`` and ``prompt_rendered`` through the attempt's writer,
before the call is sent. Without one, nothing is written.

**The tool loop (M05 D15; REA-80).** In a phase with tools, the first decision
step fits its pack into the budget less ``TOOL_OBSERVATION_RESERVE_TOKENS``
(``prepare_decision(reserved_tokens=...)``). Every later step sends the same
pack followed by the tool messages, which are current-turn messages and never
compressed; ``check_decision_step`` counts that whole input against the full
budget and fails with ``tool_context_exceeded`` (retryable, REA-143) when it does
not fit. Its ``context_meta`` is the pack's record with the step's own estimate.

**No session lock is held here.** The summary call and the budget step run
between Tx1 and the commit, outside any transaction.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

import structlog

from app.canvas.projection import CANVAS_ITEM_ID, DetailLevel, render_canvas_context
from app.context.budget import CanvasProjectionDegraded, GatewayTokenCounter, compute_budget
from app.context.compression import FittedPack, fit_for_gateway
from app.context.limits import CANVAS_TOKEN_TARGET
from app.context.ports import TokenCounter
from app.interview import service
from app.interview.context_policy import (
    CANVAS_DEGRADE_ORDER,
    NOTHING_STAGED,
    canvas_view_for,
    decision_pack,
    response_pack,
    response_phase_for,
)
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import Phase
from app.interview.phase_summaries import ensure_phase_summaries
from app.interview.service import Sessionmaker, TurnCanvas
from app.interview.tools.contracts import StagedEffects
from app.interview.workflow.context import TurnContext, build_turn_context
from app.interview.workflow.prompts import prompt_ref_for, render_pack
from app.llm.contracts import ChatMessage, Correlation, PromptRef
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway
from app.observability.debug_traces import DebugTraceWriter

logger = structlog.stdlib.get_logger(__name__)


class SummarizedContextAssembler:
    """The ``ContextAssembler`` of M03: the turn's inputs and the completed phases' summaries."""

    def __init__(
        self,
        sessionmaker: Sessionmaker,
        gateway: LlmGateway,
        correlation: Correlation,
        *,
        trace: DebugTraceWriter | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._gateway = gateway
        self._correlation = correlation
        self._trace = trace

    async def assemble(self, *, turn_id: uuid.UUID, now: datetime) -> TurnContext:
        inputs = await service.load_turn_inputs(self._sessionmaker, turn_id=turn_id)
        context = build_turn_context(inputs, now=now)
        summaries = await ensure_phase_summaries(
            self._sessionmaker,
            self._gateway,
            session_id=context.session_id,
            correlation=self._correlation,
            trace=self._trace,
        )
        return replace(context, summaries=summaries)


@dataclass(frozen=True)
class PreparedCall:
    """What one call sends and records."""

    messages: list[ChatMessage]
    prompt_ref: PromptRef
    # ``ContextMeta`` as JSON, for ``LlmRequest.context_meta`` (D13).
    context_meta: dict[str, Any]
    # The ``<candidate_message>`` ids of the pack as sent (A5).
    evidence_message_ids: frozenset[str]


def log_ids(correlation: Correlation, attempt: int) -> dict[str, object]:
    """The ids every context log line of a turn carries (D13)."""
    return {
        "session_id": str(correlation.session_id) if correlation.session_id else None,
        "turn_id": str(correlation.turn_id) if correlation.turn_id else None,
        "request_id": correlation.request_id,
        "attempt": attempt,
    }


async def trace_prepared(
    trace: DebugTraceWriter | None, fitted: FittedPack, prompt_ref: PromptRef
) -> None:
    """``context_assembly`` and ``prompt_rendered`` for one call, when tracing is on."""
    if trace is None:
        return
    await trace.prepared_call(
        task=fitted.pack.task,
        policy_version=fitted.pack.policy_version,
        items=fitted.pack.items,
        context_meta=fitted.meta.model_dump(mode="json"),
        prompt_ref=prompt_ref,
        messages=fitted.messages,
    )


@dataclass(frozen=True)
class CanvasFit:
    """The detail level a call sends, and the event when it is not ``full``."""

    detail_level: DetailLevel
    event: CanvasProjectionDegraded | None


async def fit_canvas_projection(
    canvas: TurnCanvas,
    *,
    counter: TokenCounter,
    model: str,
    target: int = CANVAS_TOKEN_TARGET,
) -> CanvasFit:
    """The first level of ``CANVAS_DEGRADE_ORDER`` within ``target`` tokens, else the last.

    Deterministic for a given counter: the same graph, model and target give
    the same level. IDs, types, labels and edges are in every level.
    """
    measured: dict[DetailLevel, int] = {}
    level: DetailLevel = CANVAS_DEGRADE_ORDER[0]
    for level in CANVAS_DEGRADE_ORDER:
        item = render_canvas_context(canvas.graph, canvas.revision_no, level)
        message = ChatMessage(role=item.role, content=item.content)
        measured[level] = (await counter.count(model=model, messages=[message])).tokens
        if measured[level] <= target:
            break
    first = CANVAS_DEGRADE_ORDER[0]
    if level == first:
        return CanvasFit(detail_level=level, event=None)
    event = CanvasProjectionDegraded(
        item_id=CANVAS_ITEM_ID,
        from_level=first,
        to_level=level,
        tokens_before=measured[first],
        tokens_after=measured[level],
        target=target,
    )
    return CanvasFit(detail_level=level, event=event)


async def _canvas_detail(
    gateway: LlmGateway,
    context: TurnContext,
    *,
    phase: Phase,
    task: Literal["decision", "response"],
    log_context: Mapping[str, object],
) -> tuple[DetailLevel, tuple[CanvasProjectionDegraded, ...]]:
    """The canvas detail level of one call speaking for ``phase``, and its event."""
    if context.canvas is None or canvas_view_for(phase) != "full":
        return CANVAS_DEGRADE_ORDER[0], ()  # the counts or the no-canvas text: nothing to size
    fit = await fit_canvas_projection(
        context.canvas, counter=GatewayTokenCounter(gateway), model=gateway.model_for(task)
    )
    if fit.event is None:
        return fit.detail_level, ()
    # Levels and counts only. No key contains "token": the M00 redaction masks it.
    logger.info(
        "canvas_projection_degraded",
        **log_context,
        task=task,
        from_level=fit.event.from_level,
        to_level=fit.event.to_level,
        estimated_before=fit.event.tokens_before,
        estimated_after=fit.event.tokens_after,
        target=fit.event.target,
    )
    return fit.detail_level, (fit.event,)


async def prepare_decision(
    gateway: LlmGateway,
    context: TurnContext,
    *,
    log_context: dict[str, object],
    trace: DebugTraceWriter | None = None,
    reserved_tokens: int = 0,
) -> PreparedCall:
    """The decision call of ``context``: its pack fitted to the budget and rendered.

    ``reserved_tokens`` is held back for the tool messages of later steps (M05 D15).
    Raises ``context_window_unknown`` or ``context_budget_exceeded`` (D14).
    """
    detail, events = await _canvas_detail(
        gateway, context, phase=context.phase, task="decision", log_context=log_context
    )
    pack = decision_pack(context, summaries=context.summaries, canvas_detail=detail)
    fitted = await fit_for_gateway(
        pack,
        gateway=gateway,
        render=render_pack,
        log_context=log_context,
        events=events,
        reserved_tokens=reserved_tokens,
    )
    current = context.phase.value
    current_ids = {str(entry.message_id) for entry in context.transcript if entry.phase == current}
    evidence = frozenset(
        item.id for item in fitted.pack.items if item.role == "user" and item.id in current_ids
    )
    prompt_ref = prompt_ref_for("decision", context.phase)
    await trace_prepared(trace, fitted, prompt_ref)
    return PreparedCall(
        messages=fitted.messages,
        prompt_ref=prompt_ref,
        context_meta=fitted.meta.model_dump(mode="json"),
        evidence_message_ids=evidence,
    )


async def check_decision_step(
    gateway: LlmGateway,
    prepared: PreparedCall,
    messages: list[ChatMessage],
    *,
    log_context: Mapping[str, object],
) -> dict[str, Any]:
    """The ``context_meta`` of a later decision step, once its whole input fits (D15).

    ``messages`` are the prepared pack's messages and everything the loop added
    after them. They are counted against the full decision budget (no
    reservation now: the room it held is what these messages use). Over it:
    ``tool_context_exceeded`` (REA-143); nothing is compressed or cut at this
    point. The pack fitted at the first step, so the tool messages of this
    attempt are what overflow, and a retry starts with a fresh tool budget.
    """
    model = gateway.model_for("decision")
    budget = compute_budget(
        task="decision",
        provider=gateway.session_provider,
        window=gateway.model_window(model),
        configured_max_input_tokens=gateway.configured_max_input_tokens,
    )
    estimate = await GatewayTokenCounter(gateway).count(model=model, messages=messages)
    if estimate.tokens > budget.input_budget:
        # Numbers only; no key contains "token" (the M00 redaction masks it).
        logger.warning(
            "tool_context_exceeded",
            **log_context,
            task="decision",
            step="tool_loop",
            input_budget=budget.input_budget,
            estimated_input=estimate.tokens,
        )
        raise LlmError(
            "the decision step's tool results do not fit the model's input budget",
            code="tool_context_exceeded",
        )
    return {**prepared.context_meta, "estimated_input_tokens": estimate.tokens}


async def prepare_response(
    gateway: LlmGateway,
    context: TurnContext,
    approved: ApprovedAction,
    *,
    log_context: dict[str, object],
    trace: DebugTraceWriter | None = None,
    staged: StagedEffects = NOTHING_STAGED,
) -> PreparedCall:
    """The response call for ``approved``: its pack fitted to the budget and rendered.

    ``staged`` is the turn's ``StagedEffects``; a staged constraint is introduced
    by the reply (M05 D9)."""
    rules_phase, _ = response_phase_for(context.phase, approved)
    detail, events = await _canvas_detail(
        gateway, context, phase=rules_phase, task="response", log_context=log_context
    )
    pack = response_pack(
        context, approved, summaries=context.summaries, canvas_detail=detail, staged=staged
    )
    fitted = await fit_for_gateway(
        pack, gateway=gateway, render=render_pack, log_context=log_context, events=events
    )
    prompt_ref = prompt_ref_for("response", rules_phase)
    await trace_prepared(trace, fitted, prompt_ref)
    return PreparedCall(
        messages=fitted.messages,
        prompt_ref=prompt_ref,
        context_meta=fitted.meta.model_dump(mode="json"),
        evidence_message_ids=frozenset(),
    )
