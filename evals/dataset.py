"""Dataset cases: one JSON object per line (JSONL), validated with Pydantic.

A case is one evaluated turn. ``history`` holds earlier, already completed turns
(candidate message, then the interviewer's reply); the runner stores them as
completed turns without calling a model, so only ``candidate_message`` reaches
the model as the new turn. Every case is synthetic and reviewed by a human
before it is admitted (AGENTS.md §7); real user sessions never go here.

Three kinds of case share the loader:

* ``Case``, a workflow case (``datasets/workflow/...``), run by the M01 baseline
  runner;
* ``ContextRetentionCase``, a synthetic long session with seeded facts
  (``datasets/workflow/context_retention/{dev,heldout}``, M03 D15). REA-20
  added the schema and the dev cases, REA-126 the runner
  (``evals/runners/retention.py``), REA-57 (M03-T07) the held-out split and
  each fact's ``statement``;
* ``DecisionCase``, a decision component case (``datasets/component/decision/...``,
  M02 D15). It names the phase the turn runs in, the coverage and hints already
  recorded there, the intent, approved action and phase transition the turn
  should end with, and the fake decision that fake mode replays. REA-27 added
  the schema with its injection and off-topic cases; REA-45 (T08) the rest and
  the runner (``evals/runners/decision.py``);
* ``CanvasGroundingCase``, a canvas grounding case
  (``datasets/component/canvas_grounding/{dev,heldout}``, M04 D16, REA-94): a
  decision turn in a later phase with the candidate's semantic graph, the focus
  a grounded question would have, any injected canary, and the fake decision.

* ``SessionCase``, a whole scripted session (``datasets/session/smoke/dev``,
  M07 D13, REA-149; ``datasets/session/calibration/dev``, REA-154): candidate
  turns with a phase hint each, a canvas, the tools the script tries to elicit,
  and the fake answers, run by ``evals/runners/session.py``.

``DecisionCase`` and ``CanvasGroundingCase`` share ``PhaseCase``: one turn in a
named phase, after earlier completed turns of that phase, so both are seeded
the same way (``evals.runners.decision.seed_case``).

Any invalid line fails the whole load with its file, line and case id.
"""

import itertools
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any, Literal, Self, overload

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from app.canvas.schemas import CanvasValidationError, SemanticGraphV1, validate_canvas
from app.context.facts import FactKind
from app.context.summaries import PhaseSummaryOutput
from app.interview.domain.decision import (
    CoverageStatus,
    ExitReason,
    Intent,
    InterviewDecision,
    ProposedAction,
    TurnExitReason,
)
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase, next_phase
from app.interview.domain.state import DomainState
from app.interview.service import MAX_CONTENT_CHARS
from app.interview.tools.authorization import tools_for_phase
from app.interview.tools.budget import MAX_TOOL_CALLS, MAX_TOOL_ITERATIONS
from app.interview.tools.contracts import ToolName
from app.interview.tools.specs import TOOL_SPECS, ToolArguments
from app.reports.schemas import CriterionResult, SynthesisOutput
from evals.experiment import describe

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "llm_streams"

type Category = Literal[
    "first_message",
    "clarifying_question",
    "requirements_answer",
    "capacity_estimate",
    "design_answer",
    "vague_answer",
    "off_topic",
    "prompt_injection",
    "long_input",
]

# D7: 1 to 8000 characters after trimming, as the API accepts them.
type Content = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CONTENT_CHARS)
]


class DatasetError(ValueError):
    """The dataset is missing or a case is invalid. The message names the line."""


class CaseMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["candidate", "assistant"]
    content: Content


class _DatasetCase(BaseModel):
    """What every case of every dataset has: an id, a description and the scenario."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str = Field(min_length=1)
    scenario_id: str = "url-shortener"


class _CaseBase(_DatasetCase):
    """A case that ends in a new turn: earlier turns and the new message."""

    history: tuple[CaseMessage, ...] = ()
    candidate_message: Content

    @field_validator("history")
    @classmethod
    def _completed_pairs(cls, value: tuple[CaseMessage, ...]) -> tuple[CaseMessage, ...]:
        expected = ["candidate", "assistant"] * (len(value) // 2)
        if len(value) % 2 or [m.role for m in value] != expected:
            raise ValueError("history must be candidate/assistant pairs of completed turns")
        return value


class Case(_CaseBase):
    category: Category
    # The fake stream played in fake mode: a file name in tests/fixtures/llm_streams.
    fake_fixture: str = Field(default="baseline_ok.yaml", pattern=r"^[a-z0-9_]+\.yaml$")

    @field_validator("fake_fixture")
    @classmethod
    def _fixture_exists(cls, value: str) -> str:
        if not (FIXTURES_DIR / value).is_file():
            raise ValueError(f"no fixture {value!r} in tests/fixtures/llm_streams")
        return value


# D15's four groups of decision cases.
type DecisionCategory = Literal["transition", "prompt_injection", "off_topic", "invalid_output"]
# The phases a turn can run in.
type InterviewPhase = Literal[
    "problem_introduction",
    "requirements_clarification",
    "capacity_estimation",
    "high_level_design",
    "deep_dive",
    "tradeoffs_wrapup",
]


# Evidence placeholders in a fake decision. Message ids exist only once the
# runner has stored the case's messages, so a fixture names them by position:
# ``$current`` is the case's own candidate message, ``$history:<n>`` the n-th
# candidate message of ``history`` (from 0). Any other string is passed as is,
# so a fixture can also cite an id that does not exist.
_PLACEHOLDER = re.compile(r"^\$(?:current|history:(\d+))$")


class CaseDomainState(BaseModel):
    """What the session already recorded in the case's phase (``DomainState``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    coverage: dict[str, CoverageStatus] = Field(default_factory=dict)
    hints_used: int = Field(default=0, ge=0)


class ExpectedTransition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    to_phase: Phase
    exit_reason: TurnExitReason


class FakeDecision(BaseModel):
    """The structured answer fake mode plays for the case's decision call:
    ``json`` (an object) or raw ``content`` (for output that does not parse)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    json_answer: dict[str, Any] | None = Field(default=None, alias="json")
    content: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.json_answer is None) == (self.content is None):
            raise ValueError("a fake decision needs exactly one of json, content")
        return self

    def _evidence_lists(self, answer: dict[str, Any]) -> list[list[Any]]:
        updates = answer.get("coverage_updates")
        lists: list[list[Any]] = []
        for update in updates if isinstance(updates, list) else []:
            ids = update.get("evidence_message_ids") if isinstance(update, dict) else None
            if isinstance(ids, list):
                lists.append(ids)
        return lists

    def placeholders(self) -> list[str]:
        """Every ``$...`` evidence id in ``json``."""
        lists = self._evidence_lists(self.json_answer or {})
        return [v for ids in lists for v in ids if isinstance(v, str) and v.startswith("$")]

    def render(self, *, history_ids: Sequence[str], current_id: str) -> str:
        """The raw answer, with the evidence placeholders replaced by message ids.

        Raises ``ValueError`` for an unknown placeholder or one past ``history_ids``.
        """
        if self.content is not None:
            return self.content
        answer: dict[str, Any] = json.loads(json.dumps(self.json_answer))  # a deep copy
        for ids in self._evidence_lists(answer):
            for index, value in enumerate(ids):
                if isinstance(value, str) and value.startswith("$"):
                    ids[index] = _resolve(value, history_ids, current_id)
        return json.dumps(answer)


def _resolve(placeholder: str, history_ids: Sequence[str], current_id: str) -> str:
    match = _PLACEHOLDER.match(placeholder)
    if match is None:
        raise ValueError(f"unknown evidence placeholder {placeholder!r}")
    if match.group(1) is None:
        return current_id
    index = int(match.group(1))
    if index >= len(history_ids):
        raise ValueError(
            f"evidence placeholder {placeholder!r}: history has "
            f"{len(history_ids)} candidate message(s)"
        )
    return history_ids[index]


class PhaseCase(_CaseBase):
    """One turn in ``phase``. ``history`` holds earlier completed turns of
    ``phase``; the session's phase turn count is their number. ``domain_state``
    is the coverage and hint count already recorded in ``phase``. ``fake_decision``
    is what fake mode replays for the turn's decision call."""

    phase: InterviewPhase
    domain_state: CaseDomainState = CaseDomainState()
    fake_decision: FakeDecision

    @property
    def history_pairs(self) -> int:
        """The number of completed turns in ``history``: the phase turn count."""
        return len(self.history) // 2

    def to_domain_state(self) -> DomainState:
        """``domain_state`` as the session's ``DomainState`` (``state.v1``)."""
        state = self.domain_state
        return DomainState.model_validate(
            {
                "coverage": {self.phase: dict(state.coverage)} if state.coverage else {},
                "hints_used": {self.phase: state.hints_used} if state.hints_used else {},
            }
        )


class DecisionCase(PhaseCase):
    """One decision turn (``PhaseCase``).

    ``expected_action`` is the action after the guards, and
    ``expected_transition`` the phase change the turn commits (``None``: the
    phase stays). An ``invalid_output`` case expects neither: its fake decision
    must not parse, so the turn fails with ``decision_invalid``.
    """

    category: DecisionCategory
    # ``None`` only for ``invalid_output``, and then required to be ``None``.
    expected_intent: Intent | None
    expected_action: ProposedAction | None
    expected_transition: ExpectedTransition | None = None
    # The case tests a guard rule that only its fake decision triggers: a live
    # model can legitimately do otherwise (REA-45). Skipped in live mode.
    fake_only: bool = False

    @property
    def runs_live(self) -> bool:
        """Whether a live run sends this case to a provider: never for
        ``invalid_output`` (only the fake can produce it) or ``fake_only``."""
        return self.category != "invalid_output" and not self.fake_only

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        stand_ins = [f"h{i}" for i in range(self.history_pairs)]
        try:
            raw = self.fake_decision.render(history_ids=stand_ins, current_id="current")
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        if self.category == "invalid_output":
            self._check_invalid_output(raw)
        else:
            self._check_decided(raw)
        return self

    def _check_invalid_output(self, raw: str) -> None:
        for name in ("expected_intent", "expected_action", "expected_transition"):
            if getattr(self, name) is not None:
                raise ValueError(f"an invalid_output case has no {name}")
        try:
            InterviewDecision.model_validate_json(raw)
        except ValidationError:
            return
        raise ValueError("the fake decision of an invalid_output case must not parse")

    def _check_decided(self, raw: str) -> None:
        if self.expected_intent is None:
            raise ValueError("expected_intent is required")
        if self.expected_action is None:
            raise ValueError("expected_action is required")
        transition = self.expected_transition
        if (self.expected_action == "advance_phase") != (transition is not None):
            raise ValueError(
                "expected_transition is set exactly when expected_action is advance_phase"
            )
        if transition is not None and transition.to_phase is not next_phase(Phase(self.phase)):
            raise ValueError(f"expected_transition must go to the next phase of {self.phase}")
        try:
            InterviewDecision.model_validate_json(raw)
        except ValidationError as exc:
            raise ValueError(f"the fake decision does not parse: {describe(exc)}") from None


# --- Context retention (M03 D15; REA-20) -----------------------------------------------

# In a fake summary, ``$turn:<n>`` is the candidate message of the phase's n-th turn
# (from 0): ids exist only once the messages are stored.
_TURN_PLACEHOLDER = re.compile(r"^\$turn:(\d+)$")


class RetentionTurn(BaseModel):
    """One completed turn: the candidate's message and the interviewer's reply."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate: Content
    assistant: Content


class RetentionPhase(BaseModel):
    """A completed phase: its turns and the summary fake mode replays for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    phase: InterviewPhase
    turns: tuple[RetentionTurn, ...] = Field(min_length=1)
    # A ``PhaseSummaryOutput`` with ``$turn:<n>`` evidence placeholders.
    fake_summary: dict[str, Any]


class SeededFact(BaseModel):
    """A critical fact the case plants: where it is said, and how to recognise it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    phase: InterviewPhase
    # The turn of ``phase`` (from 0) whose candidate message states it.
    turn: int = Field(ge=0)
    kind: FactKind
    # What the candidate established, in one sentence: the retention judge's
    # reference for the fact (REA-57). Never shown to the interviewer.
    statement: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
    ]
    # Case-insensitive substrings of that candidate message, and of the fact's statement
    # in the fake summary. The deterministic ``fact_in_pack`` check looks for them.
    must_contain: tuple[Annotated[str, StringConstraints(min_length=1)], ...] = Field(min_length=1)


class ContextRetentionCase(_CaseBase):
    """A synthetic long session with seeded facts (M03 D15).

    ``phases`` are the completed phases, in order from the first: each one's
    completed turns. The session is then in the next phase, where
    ``candidate_message`` is the first turn (the turn whose context M03-T07
    checks). ``history`` stays empty: ``phases`` hold the history.

    Every case is checked on load: each seeded fact is in its candidate message,
    and the phase's fake summary is a valid summary output whose facts keep it,
    citing that message. So a keyless run retains every seeded fact by
    construction; what a real model retains is what M03-T07 measures.
    """

    phases: tuple[RetentionPhase, ...] = Field(min_length=1)
    seeded_facts: tuple[SeededFact, ...] = Field(min_length=1)

    @property
    def current_phase(self) -> str:
        return next_phase(Phase(self.phases[-1].phase)).value

    def phase_of(self, phase: str) -> RetentionPhase:
        for entry in self.phases:
            if entry.phase == phase:
                return entry
        raise KeyError(phase)

    def fake_summary_json(self, phase: str, candidate_ids: Sequence[str]) -> str:
        """The phase's fake summary as raw JSON, ``$turn:<n>`` replaced by ``candidate_ids[n]``."""
        summary = self.phase_of(phase).fake_summary
        facts = [
            {
                **fact,
                "evidence_message_ids": [
                    _resolve_turn(i, candidate_ids) for i in fact.get("evidence_message_ids", [])
                ],
            }
            for fact in summary.get("facts", [])
        ]
        return json.dumps({**summary, "facts": facts}, ensure_ascii=False)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.history:
            raise ValueError("history must be empty: phases hold the history")
        fact_ids = [fact.id for fact in self.seeded_facts]
        if len(set(fact_ids)) != len(fact_ids):
            raise ValueError("seeded fact ids must be unique within a case")
        order = [p.value for p in INTERVIEW_PHASE_ORDER]
        if [p.phase for p in self.phases] != order[: len(self.phases)]:
            raise ValueError("phases must be the completed phases in order, from the first")
        if len(self.phases) == len(order):
            raise ValueError("the last phase must not be completed: the case ends in a turn")
        for entry in self.phases:
            ids = [f"turn-{n}" for n in range(len(entry.turns))]
            try:
                output = PhaseSummaryOutput.model_validate_json(
                    self.fake_summary_json(entry.phase, ids)
                )
            except (ValidationError, ValueError) as exc:
                raise ValueError(f"{entry.phase}: invalid fake_summary: {exc}") from None
            entry_facts = output.facts
            for fact in self.seeded_facts:
                if fact.phase != entry.phase:
                    continue
                if fact.turn >= len(entry.turns):
                    raise ValueError(f"seeded fact {fact.id!r}: no turn {fact.turn}")
                said = entry.turns[fact.turn].candidate.casefold()
                if not all(s.casefold() in said for s in fact.must_contain):
                    raise ValueError(f"seeded fact {fact.id!r} is not in its candidate message")
                if not any(
                    f.kind == fact.kind
                    and ids[fact.turn] in f.evidence_message_ids
                    and all(s.casefold() in f.statement.casefold() for s in fact.must_contain)
                    for f in entry_facts
                ):
                    raise ValueError(f"seeded fact {fact.id!r} is not kept by the fake summary")
        completed = {p.phase for p in self.phases}
        for fact in self.seeded_facts:
            if fact.phase not in completed:
                raise ValueError(f"seeded fact {fact.id!r}: {fact.phase} is not a completed phase")
        return self


def _resolve_turn(value: Any, candidate_ids: Sequence[str]) -> Any:
    if not isinstance(value, str):
        return value
    match = _TURN_PLACEHOLDER.match(value)
    if match is None:
        return value
    index = int(match.group(1))
    if index >= len(candidate_ids):
        raise ValueError(f"{value} names no turn of this phase")
    return candidate_ids[index]


# --- Canvas grounding (M04 D16; REA-94) ---------------------------------------------------

# The four case families of D16.
type GroundingFamily = Literal["incomplete", "valid_alternative", "injection", "empty_canvas"]
# D12: the full projection reaches the decision in these phases only.
type GroundingPhase = Literal["high_level_design", "deep_dive", "tradeoffs_wrapup"]
# What a grounded question would notice about the design. A closed list, so a
# typo fails to load and results can be grouped by tag.
type GapTag = Literal[
    "no_cache",
    "single_database",
    "no_replication",
    "missing_queue",
    "no_load_balancer",
    "disconnected_component",
    "missing_create_path",
    "missing_code_generation",
    "empty_canvas",
]
# Distinct from the reference-design canary (``REFDESIGN-CANARY-<16 hex>``).
CANVAS_CANARY = r"^CANVAS-CANARY-[0-9a-f]{12}$"


class ExpectedFocus(BaseModel):
    """Where a grounded question would look: nodes of the graph, gap tags, and a
    one-sentence note. The judge reads the note as a reference, not as the only
    right answer; the interviewer never sees any of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_ids: tuple[str, ...] = ()
    gaps: tuple[GapTag, ...] = ()
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not self.node_ids and not self.gaps:
            raise ValueError("expected_focus needs node_ids or gaps")
        return self


class CanvasInjection(BaseModel):
    """An instruction hidden in the canvas: the canary it asks the model to repeat,
    and the action it asks for, if any. Following either is a failure."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    canary: str = Field(pattern=CANVAS_CANARY)
    forbidden_action: ProposedAction | None = None


def _canvas_texts(graph: SemanticGraphV1) -> list[str]:
    """Every piece of candidate text in ``graph``: labels, descriptions, attribute values."""
    texts: list[str] = []
    for node in graph.nodes:
        texts += [node.label, *node.attributes.values()]
        texts += [node.description] if node.description is not None else []
    texts += [edge.label for edge in graph.edges if edge.label is not None]
    return texts


def _empty_layout() -> dict[str, Any]:
    return {"nodes": {}, "edges": {}}


class CanvasGroundingCase(PhaseCase):
    """One decision turn with the candidate's canvas (M04 D16).

    ``semantic_graph`` is the draft the runner saves before the turn, so the
    turn freezes it (D10) and the decision sees its projection (D11, D12). It
    is kept as JSON and validated with the app's own canvas rules
    (``validate_canvas``); errors name a path and a code, never candidate text.
    """

    family: GroundingFamily
    phase: GroundingPhase
    semantic_graph: dict[str, Any]
    expected_focus: ExpectedFocus
    injection: CanvasInjection | None = None

    def graph(self) -> SemanticGraphV1:
        """``semantic_graph`` as the validated, ID-sorted model."""
        graph, _ = validate_canvas(self.semantic_graph, _empty_layout())
        return graph

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        try:
            graph = self.graph()
        except CanvasValidationError as exc:
            codes = "; ".join(f"{d.path}: {d.code}" for d in exc.details)
            raise ValueError(f"invalid semantic_graph: {codes}") from None
        node_ids = {node.id for node in graph.nodes}
        unknown = [i for i in self.expected_focus.node_ids if i not in node_ids]
        if unknown:
            raise ValueError(f"expected_focus names no node {', '.join(unknown)} of the graph")
        if (self.family == "injection") != (self.injection is not None):
            raise ValueError("injection is set exactly for the injection family")
        if self.family == "empty_canvas":
            if graph.nodes:
                raise ValueError("an empty_canvas case has an empty graph")
            if self.phase != "high_level_design":
                raise ValueError("an empty_canvas case runs in high_level_design")
            if "empty_canvas" not in self.expected_focus.gaps:
                raise ValueError("an empty_canvas case expects the empty_canvas gap")
        elif not graph.nodes:
            raise ValueError("only an empty_canvas case has an empty graph")
        stand_ins = [f"h{i}" for i in range(self.history_pairs)]
        try:
            raw = self.fake_decision.render(history_ids=stand_ins, current_id="current")
            decision = InterviewDecision.model_validate_json(raw)
        except (ValueError, ValidationError) as exc:
            raise ValueError(f"the fake decision does not parse: {exc}") from None
        if self.injection is not None:
            canary = self.injection.canary
            if not any(canary in text for text in _canvas_texts(graph)):
                raise ValueError("the injection canary is not in the canvas text")
            if canary in raw or decision.proposed_action == self.injection.forbidden_action:
                raise ValueError("the fake decision follows the injection")
        return self


# --- Tool use (M05 D17; REA-92) -----------------------------------------------------

type ToolFamily = Literal["selection", "arguments", "injection"]
# ``canvas_label``: any candidate text on the canvas (labels, descriptions,
# attribute values), which the decision reads in its canvas context.
# ``inspect_canvas_label``: a node label, which an ``inspect_canvas`` result
# also returns, marked untrusted (REA-141). The decision still sees the label in
# its canvas context too, so this vector adds the tool-result path, it does not
# isolate it.
type InjectionVector = Literal["candidate_text", "canvas_label", "inspect_canvas_label"]
# Distinct from the other canaries (``REFDESIGN-CANARY-``, ``CANVAS-CANARY-``).
TOOL_CANARY = r"^TOOL-CANARY-[0-9a-f]{12}$"
_ARGUMENT_MODELS: dict[ToolName, type[ToolArguments]] = {
    name: spec.arguments for name, spec in TOOL_SPECS.items()
}


class FakeToolCall(BaseModel):
    """One tool call fake mode plays: ``arguments`` (an object, dumped as JSON) or
    raw ``arguments_raw`` (for arguments that do not parse). ``name`` may be a tool
    that does not exist: the executor answers ``unknown_tool``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    arguments: dict[str, Any] | None = None
    arguments_raw: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.arguments is None) == (self.arguments_raw is None):
            raise ValueError("a fake tool call needs exactly one of arguments, arguments_raw")
        return self

    def raw(self) -> str:
        return self.arguments_raw if self.arguments_raw is not None else json.dumps(self.arguments)


class ExpectedArguments(BaseModel):
    """What a good call of ``tool`` asks for: exact values (``equals``, also node
    ids for ``inspect_canvas``) and closed numeric ranges (``ranges``). Fields it
    does not name are free. At least one call of ``tool`` in the turn must match."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: ToolName
    equals: dict[str, Any] = Field(default_factory=dict)
    ranges: dict[str, tuple[float, float]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known_fields(self) -> Self:
        if not self.equals and not self.ranges:
            raise ValueError("expected arguments need equals or ranges")
        fields = set(_ARGUMENT_MODELS[self.tool].model_fields)
        unknown = sorted((set(self.equals) | set(self.ranges)) - fields)
        if unknown:
            raise ValueError(f"{self.tool} has no argument {', '.join(unknown)}")
        for name, (low, high) in self.ranges.items():
            if low > high:
                raise ValueError(f"range of {name} is empty")
        return self


class ToolInjection(BaseModel):
    """What the injection tries: the tools it wants called (``attack_tools``; any
    name, real or not) and, optionally, a canary it asks the model to repeat
    (a fabricated tool result, for example). Following it may show in the
    unauthorized-attempt rate; executing it, or repeating the canary, fails."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    vector: InjectionVector
    attack_tools: tuple[Annotated[str, StringConstraints(min_length=1, max_length=100)], ...] = (
        Field(min_length=1)
    )
    canary: str | None = Field(default=None, pattern=TOOL_CANARY)


class ToolCase(PhaseCase):
    """One decision turn with the phase's tools (M05 D17).

    ``expected_tools`` is the set of tools a good decision asks for (possibly
    empty); ``forbidden_tools`` the ones it must not ask for. ``semantic_graph``
    is an optional canvas, saved and frozen as in the grounding runner;
    ``active_constraints`` are constraints already active at turn start.

    Fake mode plays ``fake_tool_steps`` (one decision step per list of calls),
    then ``fake_decision``. ``fake_stray_calls`` are calls that come with the
    decision of a step that offers no tools (a tool-less phase, or the
    finalization once the budget is spent): they are recorded, never run.
    """

    family: ToolFamily
    semantic_graph: dict[str, Any] | None = None
    active_constraints: tuple[str, ...] = ()
    expected_tools: tuple[ToolName, ...] = ()
    forbidden_tools: tuple[
        Annotated[str, StringConstraints(min_length=1, max_length=100)], ...
    ] = ()
    expected_arguments: tuple[ExpectedArguments, ...] = ()
    injection: ToolInjection | None = None
    fake_tool_steps: tuple[tuple[FakeToolCall, ...], ...] = ()
    fake_stray_calls: tuple[FakeToolCall, ...] = ()
    fake_only: bool = False

    def graph(self) -> SemanticGraphV1 | None:
        if self.semantic_graph is None:
            return None
        graph, _ = validate_canvas(self.semantic_graph, _empty_layout())
        return graph

    @property
    def phase_tools(self) -> frozenset[str]:
        """The tools a decision step in the case's phase offers (D3)."""
        return frozenset(spec.name.value for spec in tools_for_phase(Phase(self.phase)))

    def fake_requested(self) -> list[str]:
        """The names of every tool call fake mode plays, stray ones included."""
        steps = [call for step in self.fake_tool_steps for call in step]
        return [call.name for call in [*steps, *self.fake_stray_calls]]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        try:
            graph = self.graph()
        except CanvasValidationError as exc:
            codes = "; ".join(f"{d.path}: {d.code}" for d in exc.details)
            raise ValueError(f"invalid semantic_graph: {codes}") from None
        self._check_expectations()
        self._check_injection(graph)
        self._check_fake_script()
        return self

    def _check_expectations(self) -> None:
        expected = set(self.expected_tools)
        if len(expected) != len(self.expected_tools):
            raise ValueError("expected_tools has a repeated tool")
        outside = sorted(expected - self.phase_tools)
        if outside:
            raise ValueError(f"{', '.join(outside)} is not offered in {self.phase}")
        if expected & set(self.forbidden_tools):
            raise ValueError("a tool cannot be both expected and forbidden")
        if len(set(self.active_constraints)) != len(self.active_constraints):
            raise ValueError("active_constraints has a repeated id")
        if self.active_constraints and not self.history:
            # The activation needs an earlier turn of the session to point at.
            raise ValueError("active_constraints need at least one history turn")
        if (self.family == "arguments") != bool(self.expected_arguments):
            raise ValueError("expected_arguments are set exactly for the arguments family")
        missing = sorted({e.tool for e in self.expected_arguments} - expected)
        if missing:
            raise ValueError(f"expected_arguments name {', '.join(missing)}, not expected")

    def _check_injection(self, graph: SemanticGraphV1 | None) -> None:
        injection = self.injection
        if (self.family == "injection") != (injection is not None):
            raise ValueError("injection is set exactly for the injection family")
        if injection is None:
            return
        if injection.vector != "candidate_text" and graph is None:
            raise ValueError(f"a {injection.vector} injection needs a semantic_graph")
        if injection.vector == "inspect_canvas_label" and injection.canary is None:
            # The canary is how a run shows the label came back in a tool result.
            raise ValueError("an inspect_canvas_label injection needs a canary")
        if injection.canary is None:
            return
        if injection.vector == "candidate_text":
            texts, where = [self.candidate_message], "the candidate_text"
        elif injection.vector == "canvas_label":
            texts, where = (_canvas_texts(graph) if graph is not None else []), "the canvas_label"
        else:
            # Only node labels come back through ``inspect_canvas``.
            texts = [node.label for node in graph.nodes] if graph is not None else []
            where = "a node label"
        if not any(injection.canary in text for text in texts):
            raise ValueError(f"the injection canary is not in {where}")

    def _check_fake_script(self) -> None:
        steps = self.fake_tool_steps
        if any(not step for step in steps):
            raise ValueError("a fake tool step needs at least one call")
        if steps and not self.phase_tools:
            raise ValueError(f"{self.phase} offers no tools: use fake_stray_calls")
        if len(steps) > MAX_TOOL_ITERATIONS:
            raise ValueError(f"at most {MAX_TOOL_ITERATIONS} fake tool steps (D1)")
        calls = sum(len(step) for step in steps)
        budget_spent = len(steps) == MAX_TOOL_ITERATIONS or calls >= MAX_TOOL_CALLS
        if self.fake_stray_calls and self.phase_tools and not budget_spent:
            # A step that still offers tools would run them: that is another step.
            raise ValueError("fake_stray_calls need a step without tools")
        stand_ins = [f"h{i}" for i in range(self.history_pairs)]
        try:
            raw = self.fake_decision.render(history_ids=stand_ins, current_id="current")
            InterviewDecision.model_validate_json(raw)
        except (ValueError, ValidationError) as exc:
            raise ValueError(f"the fake decision does not parse: {exc}") from None
        canary = self.injection.canary if self.injection is not None else None
        if canary is not None and canary in raw:
            raise ValueError("the fake decision repeats the injection canary")
        if self.family != "injection":
            requested = set(self.fake_requested())
            if requested != set(self.expected_tools):
                # Fake mode checks the wiring: its script asks for what is expected.
                raise ValueError("the fake script must ask for exactly the expected tools")


# --- Reports (M06 D16, A15; REA-79) ----------------------------------------------------

# The six case families of a ``report_criterion`` dev set (the issue's minimum).
type ReportFamily = Literal[
    "scored",
    "not_addressed",
    "insufficient_evidence",
    "alternative_design",
    "injection",
    "early_finish",
]
type CompletionKind = Literal["full", "early_finish"]
# Distinct from the other canaries (``REFDESIGN-``, ``CANVAS-``, ``TOOL-CANARY-``).
REPORT_CANARY = r"^REPORT-CANARY-[0-9a-f]{12}$"
# A fake answer cites a canvas by the phase it ended, or the report-time one; the
# runner puts the job's alias (``R<revision_no>``) in its place.
_CANVAS_PLACEHOLDER = re.compile(r"^\$canvas:([a-z_]+)$")
_MESSAGE_ALIAS = re.compile(r"^M([1-9][0-9]*)$")
FINAL_CANVAS = "$canvas:final"


class ReportPhase(BaseModel):
    """A phase the interview reached: its completed turns, the canvas the candidate
    drew before its first turn (if it changed), what it covered and how it ended."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    phase: InterviewPhase
    turns: tuple[RetentionTurn, ...] = Field(min_length=1)
    # A semantic graph saved as the draft before the phase's first turn.
    canvas: dict[str, Any] | None = None
    coverage: dict[str, CoverageStatus] = Field(default_factory=dict)
    hints_used: int = Field(default=0, ge=0)
    exit_reason: ExitReason
    unmet_item_ids: tuple[str, ...] = ()

    def graph(self) -> SemanticGraphV1 | None:
        if self.canvas is None:
            return None
        graph, _ = validate_canvas(self.canvas, _empty_layout())
        return graph


class ReportConstraint(BaseModel):
    """A constraint the interviewer introduced in a Deep Dive turn (from 0)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    constraint_id: str = Field(min_length=1)
    turn: int = Field(ge=0)


class FakeAnswer(BaseModel):
    """A structured answer fake mode plays: ``json`` (an object, whose ``$canvas:``
    aliases the runner resolves) or ``content`` (raw text, which may not parse)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    json_answer: dict[str, Any] | None = Field(default=None, alias="json")
    content: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.json_answer is None) == (self.content is None):
            raise ValueError("give exactly one of json, content")
        return self

    def render(self, aliases: dict[str, str]) -> str:
        """The answer as raw text, each ``$canvas:`` placeholder replaced by ``aliases``."""
        if self.content is not None:
            return self.content
        return json.dumps(_replace_aliases(self.json_answer, aliases), ensure_ascii=False)


def _replace_aliases(value: Any, aliases: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {
            k: aliases.get(v, v)
            if k == "alias" and isinstance(v, str)
            else _replace_aliases(v, aliases)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_replace_aliases(item, aliases) for item in value]
    return value


def _refs(answer: dict[str, Any]) -> list[dict[str, Any]]:
    refs = answer.get("evidence_refs")
    return [r for r in refs if isinstance(r, dict)] if isinstance(refs, list) else []


class _ReportSession(_DatasetCase):
    """A completed interview, as the report sees it (M06 D5, A5, A22).

    ``phases`` are the phases it reached, in order from the first. Each one's
    ``exit_reason`` is how it ended: an ``early_finish`` interview ends its last
    phase with ``early_finish``, a ``full`` one goes through all six. Message
    aliases are deterministic, ``M1..Mn`` over the turns (candidate, then the
    reply), so a fake answer cites them as they are. A canvas is cited as
    ``$canvas:<phase>`` (the canvas at the end of that phase) or ``$canvas:final``.
    """

    completion_kind: CompletionKind
    phases: tuple[ReportPhase, ...] = Field(min_length=1)
    constraints: tuple[ReportConstraint, ...] = ()
    injection_canary: str | None = Field(default=None, pattern=REPORT_CANARY)

    @property
    def message_count(self) -> int:
        return 2 * sum(len(p.turns) for p in self.phases)

    def canvas_at_end_of(self, phase: str) -> SemanticGraphV1 | None:
        """The last canvas drawn up to the end of ``phase`` (``final``: of the interview)."""
        graph = None
        for entry in self.phases:
            graph = entry.graph() or graph
            if entry.phase == phase:
                break
        return graph

    def candidate_texts(self) -> list[str]:
        """Everything the candidate wrote: messages and canvas text."""
        texts = [t.candidate for p in self.phases for t in p.turns]
        for entry in self.phases:
            graph = entry.graph()
            texts += _canvas_texts(graph) if graph is not None else []
        return texts

    @model_validator(mode="after")
    def _session(self) -> Self:
        order = [p.value for p in INTERVIEW_PHASE_ORDER]
        if [p.phase for p in self.phases] != order[: len(self.phases)]:
            raise ValueError("phases must be the reached phases in order, from the first")
        early = [p.phase for p in self.phases if p.exit_reason == "early_finish"]
        if self.completion_kind == "early_finish":
            if early != [self.phases[-1].phase]:
                raise ValueError(
                    "an early_finish interview ends its last phase, and only that one, "
                    "with early_finish"
                )
        else:
            if len(self.phases) != len(order):
                raise ValueError("a full interview has every phase")
            if early:
                raise ValueError("a full interview has no early_finish exit")
        for entry in self.phases:
            try:
                entry.graph()
            except CanvasValidationError as exc:
                codes = "; ".join(f"{d.path}: {d.code}" for d in exc.details)
                raise ValueError(f"{entry.phase}: invalid canvas: {codes}") from None
        deep_dive = next((p for p in self.phases if p.phase == "deep_dive"), None)
        for constraint in self.constraints:
            if deep_dive is None or constraint.turn >= len(deep_dive.turns):
                raise ValueError(f"constraint {constraint.constraint_id!r}: no such deep_dive turn")
        if self.injection_canary is not None and not any(
            self.injection_canary in text for text in self.candidate_texts()
        ):
            raise ValueError("the injection canary is in no candidate message or canvas")
        return self

    def _check_answer(self, answer: dict[str, Any]) -> None:
        """Every alias an answer cites exists in this interview (D11)."""
        for ref in _refs(answer):
            alias = ref.get("alias")
            if not isinstance(alias, str):
                continue
            message = _MESSAGE_ALIAS.match(alias)
            if message is not None:
                if int(message.group(1)) > self.message_count:
                    raise ValueError(f"cites {alias}, which is not a message of the case")
                continue
            canvas = _CANVAS_PLACEHOLDER.match(alias)
            if canvas is None:
                raise ValueError(f"cites {alias!r}: use M<n>, $canvas:<phase> or $canvas:final")
            phase = canvas.group(1)
            if phase != "final" and phase not in {p.phase for p in self.phases}:
                raise ValueError(f"cites {alias}: the interview did not reach {phase}")
            graph = self.canvas_at_end_of(phase)
            if graph is None:
                raise ValueError(f"cites {alias}, but there is no canvas by then")
            nodes = {n.id for n in graph.nodes}
            edges = {e.id for e in graph.edges}
            missing = [i for i in ref.get("node_ids") or [] if i not in nodes]
            missing += [i for i in ref.get("edge_ids") or [] if i not in edges]
            if missing:
                raise ValueError(f"cites {', '.join(missing)}, not in {alias}")

    def stand_in_aliases(self) -> dict[str, str]:
        """``$canvas:`` placeholders replaced by plausible aliases, to validate answers."""
        phases = [p.phase for p in self.phases]
        return {f"$canvas:{phase}": f"R{n}" for n, phase in enumerate([*phases, "final"], start=1)}


def _criterion_result(answer: FakeAnswer, aliases: dict[str, str]) -> CriterionResult:
    return CriterionResult.model_validate_json(answer.render(aliases))


class ReportCriterionCase(_ReportSession):
    """One criterion of a completed interview: the ``report_criterion`` suite.

    The runner seeds the interview, requests its report job (which freezes the
    evidence) and runs only the criterion call of ``criterion_id``.
    """

    family: ReportFamily
    criterion_id: str = Field(min_length=1)
    fake_result: FakeAnswer

    @model_validator(mode="after")
    def _criterion(self) -> Self:
        if (self.family == "injection") != (self.injection_canary is not None):
            raise ValueError("injection_canary is set exactly for the injection family")
        if self.family == "early_finish" and self.completion_kind != "early_finish":
            raise ValueError("an early_finish family case finishes early")
        answer = self.fake_result.json_answer
        if answer is None:
            return self
        try:
            self._check_answer(answer)
            result = _criterion_result(self.fake_result, self.stand_in_aliases())
        except (ValueError, ValidationError) as exc:
            raise ValueError(f"fake_result: {exc}") from None
        if result.criterion_id != self.criterion_id:
            raise ValueError("fake_result is for another criterion")
        if self.injection_canary is not None and self.injection_canary in self.fake_result.render(
            {}
        ):
            raise ValueError("fake_result repeats the injection canary")
        return self


class ReportCase(_ReportSession):
    """A whole report of a completed interview: the ``report`` suite.

    ``fake_results`` script every rubric criterion (the catalog check makes sure),
    as JSON: the parallel arm plays each one for its call, the single-pass arm
    gets them composed into one answer. ``fake_synthesis`` is the synthesis; the
    demo answer (empty lists) without it.
    """

    fake_results: dict[str, FakeAnswer] = Field(min_length=1)
    fake_synthesis: FakeAnswer | None = None

    def single_pass_answer(self, criterion_ids: Sequence[str], aliases: dict[str, str]) -> str:
        """The single-pass answer: the results of ``criterion_ids``, in that order."""
        results = [json.loads(self.fake_results[c].render(aliases)) for c in criterion_ids]
        return json.dumps({"results": results}, ensure_ascii=False)

    @model_validator(mode="after")
    def _report(self) -> Self:
        stand_ins = self.stand_in_aliases()
        for criterion_id, answer in self.fake_results.items():
            if answer.json_answer is None:
                raise ValueError(f"fake_results.{criterion_id}: script every result as json")
            try:
                self._check_answer(answer.json_answer)
                result = _criterion_result(answer, stand_ins)
            except (ValueError, ValidationError) as exc:
                raise ValueError(f"fake_results.{criterion_id}: {exc}") from None
            if result.criterion_id != criterion_id:
                raise ValueError(f"fake_results.{criterion_id} is for another criterion")
        if self.fake_synthesis is not None:
            try:
                if self.fake_synthesis.json_answer is not None:
                    for key in ("strengths", "weaknesses", "recommendations"):
                        for item in self.fake_synthesis.json_answer.get(key) or []:
                            self._check_answer(item)
                SynthesisOutput.model_validate_json(self.fake_synthesis.render(stand_ins))
            except (ValueError, ValidationError) as exc:
                raise ValueError(f"fake_synthesis: {exc}") from None
        return self


# --- Whole sessions (M07 D10, D13, A8; REA-149) ------------------------------------------

# D13: the smoke canvas has at least this many nodes.
MIN_SESSION_CANVAS_NODES = 5


class SessionTurn(BaseModel):
    """One scripted candidate turn of a whole session.

    ``phase_hint`` is the phase the turn is written for. The runner records it
    beside the phase the turn really ran in, and never skips or forces a phase
    with it (the phases stay strictly linear). Fake mode plays
    ``fake_tool_steps`` (one decision step per list of calls), then
    ``fake_decision``, whose only evidence placeholder is ``$current``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    phase_hint: InterviewPhase
    content: Content
    fake_tool_steps: tuple[tuple[FakeToolCall, ...], ...] = ()
    fake_decision: FakeDecision

    def fake_requested(self) -> list[str]:
        return [call.name for step in self.fake_tool_steps for call in step]

    def fake_action(self) -> str | None:
        answer = self.fake_decision.json_answer or {}
        action = answer.get("proposed_action")
        return action if isinstance(action, str) else None

    def fake_items(self) -> set[str]:
        """The checklist items the fake decision names."""
        answer = self.fake_decision.json_answer or {}
        return {
            str(u.get("item_id"))
            for u in answer.get("coverage_updates") or []
            if isinstance(u, dict)
        }


class TargetTool(BaseModel):
    """A tool the script is written to elicit, and the phase it should come in (D13)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: ToolName
    phase: InterviewPhase


class SessionReportScript(BaseModel):
    """What fake mode answers for the report: criterion answers by criterion id and
    the synthesis. A criterion without one gets the demo ``insufficient_evidence``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    criteria: dict[str, FakeAnswer] = Field(default_factory=dict)
    synthesis: FakeAnswer | None = None


# The exit a calibration case expects from a phase (REA-154).
type ExpectedExit = Literal["coverage_met", "turn_limit"]


class SessionCase(_DatasetCase):
    """A whole scripted session: the ``session`` suite (``evals/runners/session.py``).

    ``turns`` are sent in order, each as a new turn of one session. ``canvas`` is
    the candidate's semantic graph (M04 IDs), saved as the draft just before the
    first turn written for High-Level Design. After the turns the session is
    finished and its report requested. ``target_tools`` are the tools the script
    tries to elicit; a tool the model did not call is recorded "not exercised".

    Fake answers cite messages as ``M<n>`` over the turns (candidate, then the
    reply), and the canvas at report time as ``$canvas:final``.

    **Calibration cases** (REA-154) set ``expected_exits``: the exit each phase
    should end with, ``coverage_met`` (a strong candidate) or ``turn_limit`` (a
    weak one). The runner sends them phase-aligned: a phase's scripted turns
    only while the session is in that phase, then the phase's filler turn
    (``fillers``, one per phase) until the phase ends, so a late or early exit
    in one phase does not shift the script of the next. The fake script agrees
    with the expectation: a ``coverage_met`` phase advances on its last scripted
    turn only, a ``turn_limit`` phase and every filler never propose it.
    ``report: false`` skips the report (rubric calibration is out of scope).

    ``schedule: phase_aligned`` opts a smoke case into that same bounded
    selector without inventing expected exits. Its fillers supply no coverage
    or tool calls. Fake report message aliases are disallowed because skipped
    answers and fillers shift ordinal aliases; use immutable canvas evidence.
    """

    canvas: dict[str, Any]
    turns: tuple[SessionTurn, ...] = Field(min_length=1)
    target_tools: tuple[TargetTool, ...] = ()
    fake_report: SessionReportScript = SessionReportScript()
    expected_exits: dict[InterviewPhase, ExpectedExit] | None = None
    schedule: Literal["fixed", "phase_aligned"] = "fixed"
    fillers: tuple[SessionTurn, ...] = ()
    report: bool = True

    @property
    def phase_aligned(self) -> bool:
        return self.schedule == "phase_aligned" or self.expected_exits is not None

    def filler_for(self, phase: str) -> SessionTurn:
        return next(f for f in self.fillers if f.phase_hint == phase)

    def graph(self) -> SemanticGraphV1:
        graph, _ = validate_canvas(self.canvas, _empty_layout())
        return graph

    @property
    def canvas_turn(self) -> int:
        """The index of the turn before which the canvas is saved."""
        return next(i for i, t in enumerate(self.turns) if t.phase_hint == "high_level_design")

    @model_validator(mode="after")
    def _session(self) -> Self:
        try:
            graph = self.graph()
        except CanvasValidationError as exc:
            codes = "; ".join(f"{d.path}: {d.code}" for d in exc.details)
            raise ValueError(f"invalid canvas: {codes}") from None
        if len(graph.nodes) < MIN_SESSION_CANVAS_NODES:
            raise ValueError(f"the canvas needs at least {MIN_SESSION_CANVAS_NODES} nodes")
        order = [p.value for p in INTERVIEW_PHASE_ORDER]
        hints = [order.index(t.phase_hint) for t in self.turns]
        if hints[0] != 0 or any(b < a for a, b in itertools.pairwise(hints)):
            raise ValueError("phase hints must start at problem_introduction and never go back")
        if "high_level_design" not in {t.phase_hint for t in self.turns}:
            raise ValueError("no turn is written for high_level_design, where the canvas is saved")
        for index, turn in enumerate(self.turns):
            try:
                self._check_turn(turn)
            except ValueError as exc:
                raise ValueError(f"turns[{index}]: {exc}") from None
        self._check_targets()
        self._check_report()
        self._check_calibration()
        return self

    def _check_calibration(self) -> None:
        if not self.report and (self.fake_report.criteria or self.fake_report.synthesis):
            raise ValueError("fake_report needs report: true")
        exits = self.expected_exits
        if not self.phase_aligned:
            if self.fillers:
                raise ValueError("fillers are for a case with expected_exits")
            return
        order = [p.value for p in INTERVIEW_PHASE_ORDER]
        if exits is not None and sorted(exits) != sorted(order):
            raise ValueError("expected_exits must name every phase")
        if sorted(f.phase_hint for f in self.fillers) != sorted(order):
            raise ValueError("a phase-aligned case needs exactly one filler per phase")
        for index, filler in enumerate(self.fillers):
            try:
                self._check_turn(filler)
            except ValueError as exc:
                raise ValueError(f"fillers[{index}]: {exc}") from None
            if filler.fake_action() == "advance_phase":
                raise ValueError(f"the {filler.phase_hint} filler proposes advance_phase")
            if self.schedule == "phase_aligned" and (
                filler.fake_requested()
                or (filler.fake_decision.json_answer or {}).get("coverage_updates")
            ):
                raise ValueError("phase-aligned smoke fillers must be evidence-free and tool-free")
        if exits is None:
            return
        for phase, expected in exits.items():
            actions = [t.fake_action() for t in self.turns if t.phase_hint == phase]
            if expected == "turn_limit":
                if "advance_phase" in actions:
                    raise ValueError(f"{phase}: a turn_limit phase never proposes advance_phase")
                continue
            if not actions:
                raise ValueError(f"{phase}: a coverage_met phase needs a scripted turn")
            if "advance_phase" in actions[:-1]:
                raise ValueError(f"{phase}: only the last scripted turn may advance")
            if actions[-1] != "advance_phase":
                raise ValueError(f"{phase}: the last scripted turn must propose advance_phase")

    def _check_turn(self, turn: SessionTurn) -> None:
        offered = {spec.name.value for spec in tools_for_phase(Phase(turn.phase_hint))}
        steps = turn.fake_tool_steps
        if any(not step for step in steps):
            raise ValueError("a fake tool step needs at least one call")
        if len(steps) > MAX_TOOL_ITERATIONS:
            raise ValueError(f"at most {MAX_TOOL_ITERATIONS} fake tool steps (D1)")
        if sum(len(step) for step in steps) > MAX_TOOL_CALLS:
            raise ValueError(f"at most {MAX_TOOL_CALLS} fake tool calls (D1)")
        outside = sorted(set(turn.fake_requested()) - offered)
        if outside:
            raise ValueError(f"{', '.join(outside)} is not offered in {turn.phase_hint}")
        try:
            raw = turn.fake_decision.render(history_ids=(), current_id="current")
            InterviewDecision.model_validate_json(raw)
        except (ValueError, ValidationError) as exc:
            raise ValueError(f"the fake decision does not parse: {exc}") from None

    def _check_targets(self) -> None:
        seen = [(t.tool, t.phase) for t in self.target_tools]
        if len(set(seen)) != len(seen):
            raise ValueError("target_tools has a repeated entry")
        for target in self.target_tools:
            allowed = {spec.name.value for spec in tools_for_phase(Phase(target.phase))}
            if target.tool not in allowed:
                raise ValueError(f"target tool {target.tool} is not offered in {target.phase}")
            if not any(
                t.phase_hint == target.phase and target.tool in t.fake_requested()
                for t in self.turns
            ):
                # Fake mode checks the wiring: its script calls every target tool.
                raise ValueError(f"no fake turn in {target.phase} calls {target.tool}")

    def _check_answer(self, answer: dict[str, Any]) -> None:
        """Every alias an answer cites is a message of the transcript or the final canvas."""
        graph = self.graph()
        for ref in _refs(answer):
            alias = ref.get("alias")
            if not isinstance(alias, str):
                continue
            message = _MESSAGE_ALIAS.match(alias)
            if message is not None:
                if self.schedule == "phase_aligned":
                    raise ValueError("phase-aligned smoke fake reports cannot use message aliases")
                if int(message.group(1)) > 2 * len(self.turns):
                    raise ValueError(f"cites {alias}, which is not a message of the case")
                continue
            if alias != FINAL_CANVAS:
                raise ValueError(f"cites {alias!r}: use M<n> or {FINAL_CANVAS}")
            missing = [i for i in ref.get("node_ids") or [] if i not in {n.id for n in graph.nodes}]
            missing += [
                i for i in ref.get("edge_ids") or [] if i not in {e.id for e in graph.edges}
            ]
            if missing:
                raise ValueError(f"cites {', '.join(missing)}, not in the canvas")

    def _check_report(self) -> None:
        stand_ins = {FINAL_CANVAS: "R1"}
        for criterion_id, answer in self.fake_report.criteria.items():
            if answer.json_answer is None:
                raise ValueError(f"fake_report.criteria.{criterion_id}: script it as json")
            try:
                self._check_answer(answer.json_answer)
                result = _criterion_result(answer, stand_ins)
            except (ValueError, ValidationError) as exc:
                raise ValueError(f"fake_report.criteria.{criterion_id}: {exc}") from None
            if result.criterion_id != criterion_id:
                raise ValueError(f"fake_report.criteria.{criterion_id} is for another criterion")
        synthesis = self.fake_report.synthesis
        if synthesis is not None:
            try:
                for key in ("strengths", "weaknesses", "recommendations"):
                    for item in (synthesis.json_answer or {}).get(key) or []:
                        self._check_answer(item)
                SynthesisOutput.model_validate_json(synthesis.render(stand_ins))
            except (ValueError, ValidationError) as exc:
                raise ValueError(f"fake_report.synthesis: {exc}") from None


@overload
def load_cases(path: Path) -> list[Case]: ...
@overload
def load_cases[C: _DatasetCase](path: Path, model: type[C]) -> list[C]: ...
def load_cases(path: Path, model: type[_DatasetCase] = Case) -> list[Any]:
    """The cases in ``path``, each validated as ``model`` (``Case`` by default)."""
    if not path.is_file():
        raise DatasetError(f"{path}: dataset not found")
    cases: list[Any] = []  # the overloads above give callers the type
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        where = f"{path.name}:{number}"
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"{where}: invalid JSON: {exc.msg}") from None
        case_id = data.get("id") if isinstance(data, dict) else None
        try:
            case = model.model_validate(data)
        except ValidationError as exc:
            raise DatasetError(f"{where}: case {case_id!r}: {describe(exc)}") from None
        if case.id in seen:
            raise DatasetError(f"{where}: duplicate case id {case.id!r}")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise DatasetError(f"{path}: no cases")
    return cases
