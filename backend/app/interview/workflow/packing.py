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

**No session lock is held here.** The summary call and the budget step run
between Tx1 and the commit, outside any transaction.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app.context.compression import FittedPack, fit_for_gateway
from app.interview import service
from app.interview.context_policy import decision_pack, response_pack, response_phase_for
from app.interview.domain.decision import ApprovedAction
from app.interview.phase_summaries import ensure_phase_summaries
from app.interview.service import Sessionmaker
from app.interview.workflow.context import TurnContext, build_turn_context
from app.interview.workflow.prompts import prompt_ref_for, render_pack
from app.llm.contracts import ChatMessage, Correlation, PromptRef
from app.llm.gateway import LlmGateway
from app.observability.debug_traces import DebugTraceWriter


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


async def prepare_decision(
    gateway: LlmGateway,
    context: TurnContext,
    *,
    log_context: dict[str, object],
    trace: DebugTraceWriter | None = None,
) -> PreparedCall:
    """The decision call of ``context``: its pack fitted to the budget and rendered.

    Raises ``context_window_unknown`` or ``context_budget_exceeded`` (D14).
    """
    pack = decision_pack(context, summaries=context.summaries)
    fitted = await fit_for_gateway(
        pack, gateway=gateway, render=render_pack, log_context=log_context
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


async def prepare_response(
    gateway: LlmGateway,
    context: TurnContext,
    approved: ApprovedAction,
    *,
    log_context: dict[str, object],
    trace: DebugTraceWriter | None = None,
) -> PreparedCall:
    """The response call for ``approved``: its pack fitted to the budget and rendered."""
    rules_phase, _ = response_phase_for(context.phase, approved)
    pack = response_pack(context, approved, summaries=context.summaries)
    fitted = await fit_for_gateway(
        pack, gateway=gateway, render=render_pack, log_context=log_context
    )
    prompt_ref = prompt_ref_for("response", rules_phase)
    await trace_prepared(trace, fitted, prompt_ref)
    return PreparedCall(
        messages=fitted.messages,
        prompt_ref=prompt_ref,
        context_meta=fitted.meta.model_dump(mode="json"),
        evidence_message_ids=frozenset(),
    )
