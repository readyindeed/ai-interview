"""The interview's information policies: what each call may see (M03 D4, D10, A1, A10).

**Mechanism and policy.** ``app.context`` gives the shapes (``ContextItem``,
``ContextPack``); this module decides what goes in them. A source offers every
input it can supply as an ``Offer`` tagged with its D4 input kind; a
``ContextPolicy`` names the kinds it takes and their D10 priority; and
``build_pack`` keeps exactly the offers the policy names. So "the response never
sees ``knowledge.md``" is one missing key in ``RESPONSE_POLICY``, not a branch
in some builder, and a test can read the D4 table straight off the policies.

**D4, as declared below.**

=============================================  ========  ========  =======
Input (kind)                                   Decision  Response  Summary
=============================================  ========  ========  =======
Shared rules, task and phase instructions      yes       yes       yes
Coverage checklist (and the phase progress)    yes       no        no
``knowledge.md`` (whole file: current phase)   yes (P1)  no        no
Problem statement                              yes       yes       yes
Structured facts                               yes       yes       yes
Prior-phase summaries                          yes (P3)  yes (P3)  no
Current-phase messages (verbatim)              yes (P2)  yes (P2)  no
Raw transcript of the completed phase          no        no        yes
Approved action and evaluation result          no        yes       no
Semantic canvas (M04 D12)                      yes (P1)  yes (P1)  no
Active scenario constraints (M05 D10)          yes (P0)  no        no
Constraint staged this turn (M05 D9)           no        yes (P0)  no
Constraints ``add_constraint`` may stage       yes (P0)  no        no
=============================================  ========  ========  =======

* The phase progress the M02 decision sees (phase title, turn number and limit,
  soft-target note, hints used) counts as part of the checklist row: decision
  only, P0 (approved for REA-18 on 2026-12-04). The checklist is P0 too.
* The approved action row is four P0 inputs: the action, the response brief,
  the hint text and the response phase. A10: after an approved advance the
  response speaks for the *next* phase, and the pack says so explicitly
  (``response_phase``) instead of leaving it to the session's current phase.
* The current candidate message is P0 inside the P2 current-phase messages.
* The current-phase messages start with the reply that opened the phase (M03
  A15, REA-125): the advancing turn's reply asks the new phase's opening
  question, though its turn's ``phase_at_start`` is the phase before. It is an
  ordinary P2 interviewer message, so it can be elided like the others; it is
  never coverage evidence (A5: candidate messages only), and it stays in the
  summary input of the phase before (A4). Policy versions ``@2``.
* The reference design is no input kind at all: no source can offer it.
* ``knowledge.md`` maps to no phase in the scenario schema (A8), so the whole
  file is one current-phase P1 item; P4 and P5 are empty for this scenario.

**The canvas (M04 D12, approved 2026-12-06; REA-75).** One P1, untrusted
item, ``candidate_canvas``, rendered by ``app.canvas.projection`` from the
turn's frozen revision (never the draft):

* High-Level Design, Deep Dive, Trade-offs & Wrap-up (``FULL_CANVAS_PHASES``):
  the projection, at the detail level the caller gives (``full`` unless the
  packing step degraded it to fit ``CANVAS_TOKEN_TARGET``, in the order
  ``CANVAS_DEGRADE_ORDER``).
* The earlier phases: the counts-only line.
* The summary task: never.
* The response follows the phase it speaks for (approved for REA-75, as A10):
  the reply that opens High-Level Design sees the full projection.
* A turn without a revision (from before M04): ``NO_CANVAS_TEXT``, trusted.

P1 means the D10 compression never shortens it; only the degrade step does,
and it never drops an ID, a type, a label or an edge. Policy versions ``@3``.

**Scenario constraints (M05 D9, D10; REA-63).** Authored content from the
session's snapshot catalog, so trusted and P0: never compressed away.

* ``active_constraints`` (decision): every constraint active at turn start, in
  activation order, with its title, the text the candidate was told and the
  interviewer note. ``(none)`` without any. From every phase on, once active.
* ``new_constraint`` (response): the constraint ``add_constraint`` staged in
  this turn, by title and candidate text only, so the reply can introduce it.
  The interviewer note never reaches a response, and neither do constraints
  that were already active. ``(none)`` when nothing was staged.

* ``available_constraints`` (decision, REA-80, decided 2026-12-10): in a phase
  where ``add_constraint`` is offered (Deep Dive), every catalog constraint
  that is not active yet, with its id, title, candidate text and interviewer
  note, so the model can name a valid ``constraint_id``. ``(none)`` in every
  other phase, and when every constraint is already active.

An id the catalog does not hold raises ``ValueError``: nothing is dropped
silently. Policy versions ``@4``; the decision's ``@5`` since REA-80.

**Trust (A1, approved for REA-18).** Untrusted items are candidate messages and
model output derived from them: the response brief, prior-phase summaries and
structured facts. They are rendered escaped and delimited, never as template
text. Interviewer messages are model output too; they stay in their own
``assistant`` role, as in M02.

**Live since M03-T04 (REA-31).** Every turn call is built from these packs and
fitted to its budget (``app.interview.workflow.packing``). The decision and
response templates (``decision@3``, ``response@3``) have a slot for each value
item. Rendered (``app.interview.workflow.prompts.render_pack``):

* the structured facts of all earlier phases are one JSON list inside
  ``<structured_facts>``; ``[]`` when there are none, so the slot is never empty;
* each prior-phase summary is its own item (P3 compression condenses each one),
  rendered as ``<phase_summary phase="...">`` in phase order; ``(none)`` before
  the first summary;
* the response phase is the phase's title, never its internal name, which the
  response rules forbid to mention.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from app.canvas.projection import (
    DETAIL_LEVELS,
    DetailLevel,
    render_canvas_context,
    render_canvas_counts,
)
from app.content.projection import TurnProjection
from app.content.prompts import PromptSource, default_registry
from app.content.schemas import ScenarioConstraint
from app.context.facts import StructuredFact
from app.context.models import ContextItem, ContextPack, Priority, Role
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase, content_phase
from app.interview.service import TranscriptEntry
from app.interview.tools.contracts import StagedEffects, ToolName
from app.interview.tools.specs import TOOL_SPECS
from app.interview.workflow.context import (
    PriorPhaseSummary as PriorPhaseSummary,  # moved there (REA-31); re-exported
)
from app.interview.workflow.context import TurnContext

type InputKind = Literal[
    "shared_rules",
    "task_instructions",
    "phase_instructions",
    "coverage_checklist",
    "phase_progress",
    "knowledge",
    "problem",
    "structured_facts",
    "prior_phase_summaries",
    "current_phase_messages",
    "completed_phase_transcript",
    "approved_action",
    "response_brief",
    "hint_text",
    "response_phase",
    "candidate_canvas",
    "active_constraints",
    "new_constraint",
    "available_constraints",
]

# The id of a prior-phase summary item is this prefix and the phase (``summary:deep_dive``).
SUMMARY_ITEM_PREFIX = "summary:"

# The kinds whose items are template text (prompt files), joined into the system message.
TEMPLATE_SOURCES: frozenset[str] = frozenset(
    {"shared_rules", "task_instructions", "phase_instructions"}
)

PHASE_TITLES: dict[Phase, str] = {
    Phase.PROBLEM_INTRODUCTION: "Problem introduction",
    Phase.REQUIREMENTS_CLARIFICATION: "Requirements clarification",
    Phase.CAPACITY_ESTIMATION: "Capacity estimation",
    Phase.HIGH_LEVEL_DESIGN: "High-level design",
    Phase.DEEP_DIVE: "Deep dive",
    Phase.TRADEOFFS_WRAPUP: "Trade-offs and wrap-up",
}


@dataclass(frozen=True)
class ContextPolicy:
    """The inputs one task takes, each with its D10 priority."""

    task: str
    # Recorded in ``context_meta`` (D13); bump it when the inputs change.
    version: str
    inputs: Mapping[InputKind, Priority]


P0, P1, P2, P3 = Priority.P0, Priority.P1, Priority.P2, Priority.P3

# --- The canvas (M04 D12) ----------------------------------------------------------------

type CanvasView = Literal["full", "counts"]

FULL_CANVAS_PHASES: frozenset[Phase] = frozenset(
    {Phase.HIGH_LEVEL_DESIGN, Phase.DEEP_DIVE, Phase.TRADEOFFS_WRAPUP}
)
# Over the token target: drop descriptions, then attributes (D12).
CANVAS_DEGRADE_ORDER: tuple[DetailLevel, ...] = DETAIL_LEVELS
# A turn from before M04 has no frozen revision (REA-68). The template slot is
# never left open, and the model is never shown an empty canvas that was not drawn.
NO_CANVAS_TEXT = "(no canvas for this turn)"


def canvas_view_for(phase: Phase) -> CanvasView:
    """What a call speaking for ``phase`` sees of the canvas."""
    return "full" if phase in FULL_CANVAS_PHASES else "counts"


DECISION_POLICY = ContextPolicy(
    task="decision",
    version="decision-context@5",
    inputs=MappingProxyType(
        {
            "shared_rules": P0,
            "task_instructions": P0,
            "phase_instructions": P0,
            "coverage_checklist": P0,
            "phase_progress": P0,
            "knowledge": P1,
            "problem": P0,
            "structured_facts": P0,
            "prior_phase_summaries": P3,
            "current_phase_messages": P2,
            "candidate_canvas": P1,
            "active_constraints": P0,
            "available_constraints": P0,
        }
    ),
)

RESPONSE_POLICY = ContextPolicy(
    task="response",
    version="response-context@4",
    inputs=MappingProxyType(
        {
            "shared_rules": P0,
            "task_instructions": P0,
            "phase_instructions": P0,
            "problem": P0,
            "structured_facts": P0,
            "prior_phase_summaries": P3,
            "current_phase_messages": P2,
            "approved_action": P0,
            "response_brief": P0,
            "hint_text": P0,
            "response_phase": P0,
            "candidate_canvas": P1,
            "new_constraint": P0,
        }
    ),
)

SUMMARY_POLICY = ContextPolicy(
    task="summary",
    version="summary-context@1",
    inputs=MappingProxyType(
        {
            "shared_rules": P0,
            "task_instructions": P0,
            "phase_instructions": P0,
            "problem": P0,
            "structured_facts": P0,
            # The phase being summarized, whole: never compressed (D5). Its title
            # is part of it (the ``phase_title`` value of the summary template).
            "completed_phase_transcript": P0,
        }
    ),
)


@dataclass(frozen=True)
class Offer:
    """One input a source can supply. The policy decides whether it goes in."""

    kind: InputKind
    id: str
    role: Role
    content: str
    trusted: bool
    # P0 whatever the kind's priority: the current candidate message (D10).
    essential: bool = False


def build_pack(policy: ContextPolicy, offers: Iterable[Offer]) -> ContextPack:
    """The offers ``policy`` takes, in offer order, with the policy's priorities."""
    items = []
    for offer in offers:
        priority = policy.inputs.get(offer.kind)
        if priority is None:
            continue  # D4: this task does not see this input
        items.append(
            ContextItem(
                id=offer.id,
                priority=Priority.P0 if offer.essential else priority,
                role=offer.role,
                content=offer.content,
                trusted=offer.trusted,
                source=offer.kind,
            )
        )
    return ContextPack(task=policy.task, policy_version=policy.version, items=tuple(items))


# --- Shared helpers (also used by the M02 prompts) ----------------------------------------


def response_phase_for(current: Phase, approved: ApprovedAction) -> tuple[Phase, str]:
    """The phase the reply speaks for, and the action it carries out (module spec §13).

    An advance speaks for the next phase; the advance that completes the
    interview is the ``close_interview`` reply under the last phase's rules.
    """
    if approved.action == "advance_phase" and approved.to_phase is not None:
        if approved.to_phase is Phase.COMPLETED:
            return current, "close_interview"
        return approved.to_phase, approved.action
    return current, approved.action


def checklist_text(context: TurnContext) -> str:
    config = context.scenario.phases.for_phase(content_phase(context.phase))
    lines = []
    for item in config.checklist:
        need = "required" if item.required else "optional"
        status = context.domain_state.status(context.phase, item.id)
        lines.append(f"- {item.id} ({need}, {status}): {item.label}")
    return "\n".join(lines)


def time_note(context: TurnContext) -> str:
    if context.over_soft_target:
        return (
            "This phase is past its soft time target; nothing ends because of it, but keep moving."
        )
    return "This phase is within its soft time target."


# The value of an empty constraint slot: the template slot is never left open.
NO_CONSTRAINTS_TEXT = "(none)"
NOTHING_STAGED = StagedEffects()


def _catalog_entry(context: TurnContext, constraint_id: str) -> ScenarioConstraint:
    constraint = context.scenario.constraint(constraint_id)
    if constraint is None:
        raise ValueError(f"constraint {constraint_id!r} is not in the scenario's catalog")
    return constraint


def active_constraints_text(context: TurnContext) -> str:
    """The decision's view of the active constraints: everything, the note included."""
    if not context.active_constraint_ids:
        return NO_CONSTRAINTS_TEXT
    blocks = []
    for constraint_id in context.active_constraint_ids:
        constraint = _catalog_entry(context, constraint_id)
        blocks.append(
            f"### {constraint.title} (`{constraint.id}`)\n"
            f"Told to the candidate: {constraint.candidate_text}\n"
            f"Interviewer note: {constraint.interviewer_note}"
        )
    return "\n\n".join(blocks)


def available_constraints_text(context: TurnContext) -> str:
    """What ``add_constraint`` may still stage this turn (REA-80): the catalog
    entries that are not active, in catalog order, only in a phase that offers
    the tool. The decision sees the whole entry, the note included."""
    if context.phase not in TOOL_SPECS[ToolName.ADD_CONSTRAINT].allowed_phases:
        return NO_CONSTRAINTS_TEXT
    active = set(context.active_constraint_ids)
    blocks = [
        f"### {constraint.title} (`{constraint.id}`)\n"
        f"Text for the candidate: {constraint.candidate_text}\n"
        f"Interviewer note: {constraint.interviewer_note}"
        for constraint in context.scenario.constraints
        if constraint.id not in active
    ]
    return "\n\n".join(blocks) or NO_CONSTRAINTS_TEXT


def new_constraint_text(context: TurnContext, staged: StagedEffects) -> str:
    """The response's view of the constraint staged this turn: title and candidate
    text only (D9). At most one is staged per turn."""
    if not staged.constraint_ids:
        return NO_CONSTRAINTS_TEXT
    blocks = []
    for constraint_id in staged.constraint_ids:
        constraint = _catalog_entry(context, constraint_id)
        blocks.append(f"Title: {constraint.title}\nText: {constraint.candidate_text}")
    return "\n\n".join(blocks)


# --- Offers ---------------------------------------------------------------------------------


def template_offers(source: PromptSource) -> list[Offer]:
    """The prompt files of ``source`` as template offers (also the eval's full-history pack)."""
    offers = []
    for part in source.parts:
        kind: InputKind
        if part.owner == "shared":
            kind = "shared_rules"
        elif part.phase_specific:
            kind = "phase_instructions"
        else:
            kind = "task_instructions"
        offers.append(
            Offer(kind=kind, id=part.path, role="system", content=part.text, trusted=True)
        )
    return offers


def _problem_offers(scenario: TurnProjection) -> list[Offer]:
    return [
        Offer("problem", "scenario_title", "system", scenario.title, trusted=True),
        Offer("problem", "problem", "system", scenario.problem_markdown.strip(), trusted=True),
    ]


def _facts_offers(facts: Sequence[StructuredFact]) -> list[Offer]:
    """One item, always: an empty JSON list when no earlier phase has a fact."""
    content = json.dumps(
        [fact.model_dump(mode="json") for fact in facts], ensure_ascii=False, sort_keys=True
    )
    return [Offer("structured_facts", "structured_facts", "system", content, trusted=False)]


def _message_offers(
    entries: Iterable[TranscriptEntry], kind: InputKind, *, essential_id: str | None = None
) -> list[Offer]:
    offers = []
    for entry in entries:
        message_id = str(entry.message_id)
        role: Role = "user" if entry.role == "candidate" else "assistant"
        offers.append(
            Offer(
                kind,
                message_id,
                role,
                entry.content,
                trusted=False,
                essential=message_id == essential_id,
            )
        )
    return offers


def _canvas_offer(context: TurnContext, phase: Phase, detail_level: DetailLevel) -> Offer:
    """The canvas as a call speaking for ``phase`` sees it (D12)."""
    if context.canvas is None:
        return Offer("candidate_canvas", "candidate_canvas", "system", NO_CANVAS_TEXT, True)
    canvas = context.canvas
    if canvas_view_for(phase) == "full":
        item = render_canvas_context(canvas.graph, canvas.revision_no, detail_level)
    else:
        item = render_canvas_counts(canvas.graph, canvas.revision_no)
    return Offer("candidate_canvas", item.id, item.role, item.content, trusted=item.trusted)


def _turn_offers(
    context: TurnContext,
    *,
    summaries: Sequence[PriorPhaseSummary],
    approved: ApprovedAction | None,
    canvas_detail: DetailLevel,
    staged: StagedEffects,
) -> list[Offer]:
    """Everything a turn can supply besides template text, in render order.

    The canvas is offered as the call's phase sees it: the turn's phase for the
    decision, the phase the reply speaks for when ``approved`` is given. The
    staged constraint is offered with ``approved``: only a response has one.
    """
    phase = context.phase
    ordered = sorted(summaries, key=lambda s: INTERVIEW_PHASE_ORDER.index(s.phase))
    offers = [
        *_problem_offers(context.scenario),
        Offer(
            "knowledge", "knowledge", "system", context.scenario.knowledge_markdown.strip(), True
        ),
        Offer("phase_progress", "phase_title", "system", PHASE_TITLES[phase], True),
        Offer("phase_progress", "turn_number", "system", str(context.phase_turn_count + 1), True),
        Offer("phase_progress", "max_turns", "system", str(context.limits.max_turns), True),
        Offer("phase_progress", "time_note", "system", time_note(context), True),
        Offer(
            "phase_progress",
            "hints_used",
            "system",
            str(context.domain_state.hints_used_in(phase)),
            True,
        ),
        Offer("coverage_checklist", "checklist", "system", checklist_text(context), True),
        *_facts_offers([fact for summary in ordered for fact in summary.content.facts]),
        *(
            Offer(
                "prior_phase_summaries",
                f"{SUMMARY_ITEM_PREFIX}{summary.phase.value}",
                "system",
                summary.content.summary_text,
                trusted=False,
            )
            for summary in ordered
        ),
    ]
    canvas_phase = phase if approved is None else response_phase_for(phase, approved)[0]
    offers.append(_canvas_offer(context, canvas_phase, canvas_detail))
    offers.append(
        Offer(
            "active_constraints",
            "active_constraints",
            "system",
            active_constraints_text(context),
            trusted=True,
        )
    )
    offers.append(
        Offer(
            "available_constraints",
            "available_constraints",
            "system",
            available_constraints_text(context),
            trusted=True,
        )
    )
    if approved is not None:
        response_phase, action = response_phase_for(phase, approved)
        offers += [
            Offer("approved_action", "action", "system", action, True),
            # Model output: escaped when rendered; the guard already replaced it
            # with a fixed text for ``prompt_injection`` and ``off_topic``.
            Offer(
                "response_brief",
                "response_brief",
                "system",
                approved.response_brief.strip() or "(none)",
                trusted=False,
            ),
            Offer("hint_text", "hint_text", "system", approved.hint_text or "(none)", True),
            # A10: explicit, by title (the rules forbid internal phase names).
            Offer("response_phase", "response_phase", "system", PHASE_TITLES[response_phase], True),
            Offer(
                "new_constraint",
                "new_constraint",
                "system",
                new_constraint_text(context, staged),
                trusted=True,
            ),
        ]
    current = context.phase_messages()
    current_ids = {entry.message_id for entry in current}
    offers += _message_offers(
        (e for e in context.transcript if e.message_id not in current_ids),
        "completed_phase_transcript",
    )
    offers += _message_offers(
        current,
        "current_phase_messages",
        essential_id=str(context.candidate_message_id),
    )
    return offers


def turn_offers(
    context: TurnContext,
    *,
    summaries: Sequence[PriorPhaseSummary] = (),
    approved: ApprovedAction | None = None,
    canvas_detail: DetailLevel = "full",
    staged: StagedEffects = NOTHING_STAGED,
) -> list[Offer]:
    """Every non-template input of a turn; a policy picks from them (tests use this)."""
    return _turn_offers(
        context,
        summaries=summaries,
        approved=approved,
        canvas_detail=canvas_detail,
        staged=staged,
    )


# --- Packs ----------------------------------------------------------------------------------


def decision_pack(
    context: TurnContext,
    *,
    summaries: Sequence[PriorPhaseSummary] = (),
    canvas_detail: DetailLevel = "full",
) -> ContextPack:
    """``canvas_detail`` applies only where the policy shows the full projection."""
    source = default_registry().source("decision", context.phase.value)
    offers = [
        *template_offers(source),
        *_turn_offers(
            context,
            summaries=summaries,
            approved=None,
            canvas_detail=canvas_detail,
            staged=NOTHING_STAGED,
        ),
    ]
    return build_pack(DECISION_POLICY, offers)


def response_pack(
    context: TurnContext,
    approved: ApprovedAction,
    *,
    summaries: Sequence[PriorPhaseSummary] = (),
    canvas_detail: DetailLevel = "full",
    staged: StagedEffects = NOTHING_STAGED,
) -> ContextPack:
    """``staged`` is the turn's ``StagedEffects``: its constraint is the one the
    reply introduces (D9)."""
    response_phase, _ = response_phase_for(context.phase, approved)
    source = default_registry().source("response", response_phase.value)
    offers = [
        *template_offers(source),
        *_turn_offers(
            context,
            summaries=summaries,
            approved=approved,
            canvas_detail=canvas_detail,
            staged=staged,
        ),
    ]
    return build_pack(RESPONSE_POLICY, offers)


def summary_pack(
    *,
    scenario: TurnProjection,
    phase: Phase,
    messages: Sequence[TranscriptEntry],
    facts: Sequence[StructuredFact] = (),
) -> ContextPack:
    """The input of the summary of ``phase``: its raw messages, never an earlier summary.

    ``messages`` are the messages of that phase's completed turns (A4, chosen by
    ``app.interview.phase_summaries``); ``facts`` are the earlier phases'
    structured facts (D4; approved for REA-20). The template is the manifest
    task ``summary``: the shared rules and ``summary/phase_summary.v1.md``,
    whose ``{phase_title}`` names the phase. Without earlier facts the facts
    item is an empty JSON list, so the template's slot is never left open.
    """
    offers = [
        *template_offers(default_registry().source("summary")),
        Offer("completed_phase_transcript", "phase_title", "system", PHASE_TITLES[phase], True),
        *_problem_offers(scenario),
        *_facts_offers(facts),
        *_message_offers(messages, "completed_phase_transcript"),
    ]
    return build_pack(SUMMARY_POLICY, offers)
