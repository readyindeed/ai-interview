"""The full-history baseline of the context retention experiment (M03 D15, A18; REA-126).

The retention experiment compares two ways of giving the decision call what
earlier phases established:

* ``phase_summaries`` (the app, M03): earlier phases enter as their summaries
  and structured facts; one summary call per completed phase.
* ``full_history`` (this module, eval only): earlier phases enter as their raw
  messages, verbatim; no summary call, no summaries, no facts.

**Same prompt.** The pack fills the app's own ``decision@N`` template, so both
arms record the same ``prompt_version`` and differ only in history. The
template's slots for earlier phases get the values they have before any
summary exists: ``[]`` for the structured facts and ``(none)`` for the
summaries. The earlier phases' messages come before the current phase's, in
transcript order, each candidate message in its escaped ``<candidate_message>``
element (A1), as at runtime. The template still reads "Summaries of earlier
phases: (none)" with that history above it; results should say so.

**Budget.** The D8 budget of the session's model applies unchanged. The
completed phases' messages are P0: never compressed. A history that does not
fit fails the run with ``context_budget_exceeded``, which the experiment reports
as that run's outcome. P2 elision would make the baseline a partial history
and mix a budget effect into the comparison. The current phase keeps its
runtime priorities (P2, the current candidate message P0).

**Coverage evidence (A5)** is, as at runtime, the current phase's candidate
messages of the pack as sent; an earlier phase's message is never evidence.

The app never imports this module: the runtime turn graph, its policies and
its tests are unchanged. ``context_meta`` records the policy version
``decision-context-full-history@4``, so a stored call says which context it had.
"""

import uuid
from dataclasses import replace
from datetime import datetime
from types import MappingProxyType

from app.content.prompts import default_registry
from app.context.compression import fit_for_gateway
from app.context.models import ContextPack, Priority
from app.interview import service
from app.interview.context_policy import (
    DECISION_POLICY,
    ContextPolicy,
    build_pack,
    template_offers,
    turn_offers,
)
from app.interview.service import Sessionmaker
from app.interview.workflow.context import TurnContext, build_turn_context
from app.interview.workflow.packing import PreparedCall
from app.interview.workflow.prompts import prompt_ref_for, render_pack
from app.llm.gateway import LlmGateway

FULL_HISTORY_DECISION_POLICY = ContextPolicy(
    task="decision",
    # @2 (REA-75): the inputs come from DECISION_POLICY, which gained the canvas (M04 D12).
    # @3 (REA-63): ... and the active constraints (M05 D10).
    # @4 (REA-80): ... and the constraints add_constraint may still stage.
    version="decision-context-full-history@4",
    inputs=MappingProxyType(
        {
            **{
                kind: priority
                for kind, priority in DECISION_POLICY.inputs.items()
                if kind != "prior_phase_summaries"
            },
            "completed_phase_transcript": Priority.P0,
        }
    ),
)


class FullHistoryAssembler:
    """The turn's inputs, without phase summaries: the baseline makes no summary call."""

    def __init__(self, sessionmaker: Sessionmaker) -> None:
        self._sessionmaker = sessionmaker

    async def assemble(self, *, turn_id: uuid.UUID, now: datetime) -> TurnContext:
        inputs = await service.load_turn_inputs(self._sessionmaker, turn_id=turn_id)
        return build_turn_context(inputs, now=now)


def full_history_decision_pack(context: TurnContext) -> ContextPack:
    """The decision pack with every earlier phase's messages instead of summaries.

    ``context.summaries`` is ignored: the baseline never sees a summary or a fact.
    """
    source = default_registry().source("decision", context.phase.value)
    offers = [*template_offers(source), *turn_offers(context)]
    return build_pack(FULL_HISTORY_DECISION_POLICY, offers)


async def prepare_full_history_decision(
    gateway: LlmGateway, context: TurnContext, *, log_context: dict[str, object]
) -> PreparedCall:
    """``prepare_decision`` for the baseline: the same budget, render and evidence rule.

    Raises ``context_window_unknown`` or ``context_budget_exceeded`` (D14).
    """
    pack = full_history_decision_pack(replace(context, summaries=()))
    fitted = await fit_for_gateway(
        pack, gateway=gateway, render=render_pack, log_context=log_context
    )
    current = context.phase.value
    current_ids = {str(entry.message_id) for entry in context.transcript if entry.phase == current}
    evidence = frozenset(
        item.id for item in fitted.pack.items if item.role == "user" and item.id in current_ids
    )
    return PreparedCall(
        messages=fitted.messages,
        prompt_ref=prompt_ref_for("decision", context.phase),
        context_meta=fitted.meta.model_dump(mode="json"),
        evidence_message_ids=evidence,
    )
