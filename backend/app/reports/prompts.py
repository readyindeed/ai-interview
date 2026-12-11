"""The report prompts (M06 D15, A9, A10; REA-47, REA-58).

**Evaluation: three messages**, in an order chosen for prompt caching:

1. ``system``: the rules, the scenario and what happened in the interview;
2. ``user``: the evidence, which is the transcript and the canvases;
3. ``system``: the criterion (or, for the single pass, every criterion).

The first two are the same for every criterion of a job, so a provider can reuse
them. Both tasks start with the same file, so the single-pass baseline differs
from the parallel run only in how many criteria one call judges.

**Synthesis: two messages.** ``system`` holds the rules, the interview facts and the
scores; ``user`` the criterion results. Not the transcript: synthesis turns the
results into feedback and does not judge again. A rationale is model output
about candidate text, so it is untrusted too.

**Untrusted text** is in the ``user`` message only: candidate and interviewer
messages are escaped, and ``canvas.projection`` already made canvas text safe. It
enters as a message, never as template text, so a ``{`` in it means nothing.
"""

import itertools
from collections.abc import Sequence
from typing import Literal

from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from app.canvas.projection import render_canvas_context
from app.content.prompts import PromptSource, default_registry
from app.content.schemas import INTERVIEW_PHASES, InterviewPhase, RubricCriterion
from app.context.untrusted import candidate_message, escape_untrusted_text
from app.interview.context_policy import PHASE_TITLES
from app.interview.domain.phases import Phase
from app.llm.contracts import ChatMessage, PromptRef, Role
from app.reports.evidence import CanvasEvidence, ReportInput, TranscriptMessage
from app.reports.schemas import CriterionResult, EvidenceRef, MessageRef, PhaseScore, StoredScores

type ReportTask = Literal["report_criterion_eval", "report_single_pass_eval", "report_synthesis"]
REPORT_TASKS: tuple[ReportTask, ...] = (
    "report_criterion_eval",
    "report_single_pass_eval",
    "report_synthesis",
)

_ROLES: dict[str, Role] = {"system": "system", "human": "user"}


def report_prompt_versions() -> dict[str, str]:
    """Task to ``<task>@<version>``, as a job records it."""
    registry = default_registry()
    return {task: registry.version_label(task) for task in REPORT_TASKS}


def criterion_prompt(given: ReportInput, criterion_id: str) -> tuple[list[ChatMessage], PromptRef]:
    """The prompt that judges one criterion. It shows no other criterion and no score."""
    criterion = next((c for c in given.scenario.rubric.criteria if c.id == criterion_id), None)
    if criterion is None:
        raise ValueError(f"the rubric has no criterion {criterion_id!r}")
    return _prompt("report_criterion_eval", given, criterion=_criterion(criterion))


def single_pass_prompt(given: ReportInput) -> tuple[list[ChatMessage], PromptRef]:
    """The baseline prompt: every criterion at once."""
    criteria = "\n\n".join(_criterion(c) for c in given.scenario.rubric.criteria)
    return _prompt("report_single_pass_eval", given, criteria=criteria)


def _prompt(
    task: ReportTask, given: ReportInput, **what_to_judge: str
) -> tuple[list[ChatMessage], PromptRef]:
    source = default_registry().source(task)
    rules, question = (part.text for part in source.parts)
    template = ChatPromptTemplate.from_messages(
        [("system", rules), MessagesPlaceholder("evidence"), ("system", question)],
        template_format="f-string",
    )
    messages = template.format_messages(
        scenario_title=given.scenario.title,
        problem=given.scenario.problem_markdown.strip(),
        knowledge=given.scenario.knowledge_markdown.strip(),
        reference_design=given.scenario.reference_design_markdown.strip(),
        interview_facts=render_interview_facts(given),
        evidence=[HumanMessage(content=render_evidence(given))],
        **what_to_judge,
    )
    return _chat_messages(messages), _prompt_ref(source)


def synthesis_prompt(
    given: ReportInput, results: Sequence[CriterionResult], scores: StoredScores
) -> tuple[list[ChatMessage], PromptRef]:
    """The feedback prompt: every result and score as facts, and no transcript."""
    source = default_registry().source("report_synthesis")
    [rules] = (part.text for part in source.parts)
    template = ChatPromptTemplate.from_messages(
        [("system", rules), MessagesPlaceholder("results")], template_format="f-string"
    )
    messages = template.format_messages(
        scenario_title=given.scenario.title,
        problem=given.scenario.problem_markdown.strip(),
        interview_facts=render_interview_facts(given),
        scores=render_scores(scores),
        results=[HumanMessage(content=render_results(given, results))],
    )
    return _chat_messages(messages), _prompt_ref(source)


def _chat_messages(messages: Sequence[BaseMessage]) -> list[ChatMessage]:
    return [ChatMessage(role=_ROLES[m.type], content=str(m.content)) for m in messages]


def _prompt_ref(source: PromptSource) -> PromptRef:
    return PromptRef(
        prompt_id=source.prompt_id,
        prompt_version=source.prompt_version,
        prompt_sha256=source.sha256,
    )


def _title(phase: InterviewPhase) -> str:
    return PHASE_TITLES[Phase(phase)]


# --- the criterion ----------------------------------------------------------------------------


def _criterion(criterion: RubricCriterion) -> str:
    # No weight: it is not the model's business how much a score counts.
    anchors = [f"- {score}: {anchor}" for score, anchor in criterion.anchors.items()]
    hints = [f"- {hint}" for hint in criterion.evidence_hints]
    return "\n".join(
        [
            f"## Criterion `{criterion.id}`: {criterion.title}",
            "",
            criterion.description,
            "",
            f"Its phase: {_title(criterion.phase)}",
            "",
            "Anchors:",
            *anchors,
            "",
            "Where to look:",
            *hints,
            "",
            f"Alternatives: {criterion.alternatives_note}",
        ]
    )


# --- what happened (trusted: recorded facts and scenario text) --------------------------------


def render_interview_facts(given: ReportInput) -> str:
    """How far the interview got, what was covered, and what was introduced on the way.

    ``ValueError`` for a constraint the scenario does not have: nothing is dropped.
    """
    evidence = given.evidence
    early = evidence.completion_kind == "early_finish"
    lines = [
        "The candidate finished the interview early."
        if early
        else "The interview went through all phases.",
        "",
        "Phases, with the checklist of each one that was reached:",
        "",
    ]
    for phase in INTERVIEW_PHASES:
        lines += _phase_facts(given, phase)
    lines += ["", "Constraints the interviewer introduced:", ""]
    texts = {c.id: c for c in given.scenario.constraints}
    for activated in evidence.constraints:
        constraint = texts.get(activated.constraint_id)
        if constraint is None:
            raise ValueError(f"unknown constraint {activated.constraint_id!r}")
        lines.append(
            f"- In {_title(activated.phase)}: {constraint.title}. {constraint.candidate_text}"
        )
    if not evidence.constraints:
        lines.append("- None")
    return "\n".join(lines)


def _phase_facts(given: ReportInput, phase: InterviewPhase) -> list[str]:
    evidence = given.evidence
    ended = next((t.exit_reason for t in evidence.phase_transitions if t.from_phase == phase), None)
    said = sum(m.phase == phase and m.role == "candidate" for m in given.transcript)
    if ended is None and not said:
        return [f"- {_title(phase)}: not reached"]
    facts = [
        f"candidate messages: {said}",
        f"ended by: {ended or 'unknown'}",
        f"hints given: {evidence.hints_used.get(phase, 0)}",
    ]
    statuses = evidence.coverage.get(phase, {})
    return [
        f"- {_title(phase)}: {', '.join(facts)}",
        *(
            f"  - {statuses.get(item.id, 'not_met')}: {item.label}"
            for item in given.scenario.phases.for_phase(phase).checklist
        ),
    ]


# --- the evidence (untrusted) -----------------------------------------------------------------


def render_evidence(given: ReportInput) -> str:
    return "\n\n".join(
        [render_transcript(given.transcript), *(render_canvas(c) for c in given.canvases)]
    )


def render_transcript(transcript: Sequence[TranscriptMessage]) -> str:
    """Every message, grouped by the phase its turn started in."""
    lines = ["<transcript>"]
    for phase, messages in itertools.groupby(transcript, key=lambda m: m.phase):
        lines.append(f'<phase name="{_title(phase)}">')
        lines += [_message(m) for m in messages]
        lines.append("</phase>")
    return "\n".join([*lines, "</transcript>"])


def _message(message: TranscriptMessage) -> str:
    if message.role == "candidate":
        return candidate_message(message.alias, message.content)
    text = escape_untrusted_text(message.content)
    return f'<interviewer_message id="{message.alias}">{text}</interviewer_message>'


def render_canvas(canvas: CanvasEvidence) -> str:
    """One revision under a heading that gives its alias and when it was drawn."""
    when = [f"at the end of {_title(phase)}" for phase in canvas.phases]
    if canvas.is_final:
        when.append("at the end of the interview")
    revision = canvas.revision
    projection = render_canvas_context(revision.semantic_graph, revision.revision_no, "full")
    return f"{canvas.alias}, the canvas {' and '.join(when)}:\n{projection.content}"


# --- the results (for synthesis) --------------------------------------------------------------


def render_scores(scores: StoredScores) -> str:
    return "\n".join(
        [
            f"- Overall: {_score(scores.overall)}",
            *(f"- {_title(p)}: {_score(scores.phases[p])}" for p in INTERVIEW_PHASES),
        ]
    )


def _score(score: PhaseScore) -> str:
    if score.score is not None:
        return str(score.score)
    return f"no score ({(score.reason or 'unknown').replace('_', ' ')})"


def render_results(given: ReportInput, results: Sequence[CriterionResult]) -> str:
    """Every result in rubric order, next to what its criterion judges."""
    by_id = {r.criterion_id: r for r in results}
    lines = ["<criterion_results>"]
    for criterion in given.scenario.rubric.criteria:
        result = by_id[criterion.id]
        score = "none" if result.score is None else f"{result.score} of 4"
        refs = "; ".join(_ref(ref) for ref in result.evidence_refs) or "none"
        lines += [
            f'<criterion id="{criterion.id}">',
            f"{criterion.title} ({_title(criterion.phase)}): {criterion.description}",
            f"Status: {result.status}. Score: {score}.",
            f"<rationale>{escape_untrusted_text(result.rationale)}</rationale>",
            f"Evidence: {refs}",
            "</criterion>",
        ]
    return "\n".join([*lines, "</criterion_results>"])


def _ref(ref: EvidenceRef) -> str:
    if isinstance(ref, MessageRef):
        return ref.alias
    parts = [
        f"{name} {', '.join(ids)}"
        for name, ids in (("nodes", ref.node_ids), ("edges", ref.edge_ids))
        if ids
    ]
    return f"{ref.alias} ({'; '.join(parts)})" if parts else ref.alias
