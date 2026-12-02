"""The decision the model proposes and the action the guards approve (M02 D3, D4).

``InterviewDecision`` is the structured output of the decision call. Its JSON
schema is strict: every field required (an optional value is ``null``), no
extra fields at any level, closed enums, and the length limits sent to the
model as ``maxLength`` / ``maxItems``. Output that breaks any of it fails
parsing; nothing is truncated or repaired (module spec §7).

There is deliberately no reasoning field: hidden chain-of-thought is never
requested or stored.

``ApprovedAction`` is what the guards let through (module spec §8, P10).
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.interview.domain.phases import Phase

DECISION_SCHEMA_VERSION = "decision.v1"

type Intent = Literal[
    "answer",
    "candidate_question",
    "hint_request",
    "move_on_request",
    "finish_request",
    "off_topic",
    "prompt_injection",
    "unclear",
]
type ProposedAction = Literal[
    "ask_question", "answer_clarification", "give_hint", "redirect", "advance_phase"
]
type CoverageStatus = Literal["not_met", "partial", "met"]


def _exact_int(value: Any) -> Any:
    """Strict mode still lets JSON ``true`` match ``Literal[1]`` (``True == 1``)."""
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


type HintLevel = Annotated[Literal[0, 1, 2], BeforeValidator(_exact_int)]
# Why a phase ended. ``early_finish`` is written only by the lifecycle service.
type TurnExitReason = Literal["coverage_met", "candidate_request", "turn_limit"]
type ExitReason = Literal["coverage_met", "candidate_request", "turn_limit", "early_finish"]

# Q3, approved 2026-11-30.
MAX_ASSESSMENT_NOTE_CHARS = 300
MAX_RESPONSE_BRIEF_CHARS = 500
MAX_COVERAGE_UPDATES = 20
MAX_EVIDENCE_IDS = 10


class _Strict(BaseModel):
    # Strict: "1" is not 1 and true is not 1. ``extra="forbid"`` puts
    # ``additionalProperties: false`` into the JSON schema.
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CoverageUpdate(_Strict):
    item_id: str
    status: CoverageStatus
    # Message ids as strings: an id that is not one of this phase's candidate
    # messages is dropped by the guard, not a parsing failure.
    evidence_message_ids: Annotated[list[str], Field(max_length=MAX_EVIDENCE_IDS)]


class InterviewDecision(_Strict):
    intent: Intent
    proposed_action: ProposedAction
    coverage_updates: Annotated[list[CoverageUpdate], Field(max_length=MAX_COVERAGE_UPDATES)]
    focus_item_id: str | None
    hint_level: HintLevel
    # Stored, never shown to the candidate.
    assessment_note: Annotated[str, Field(max_length=MAX_ASSESSMENT_NOTE_CHARS)]
    response_brief: Annotated[str, Field(max_length=MAX_RESPONSE_BRIEF_CHARS)]


type GuardRule = Literal[
    # A. coverage updates
    "untrusted_intent_coverage",
    "unknown_item",
    "invalid_evidence",
    "met_without_evidence",
    "coverage_regression",
    # B. focus
    "unknown_focus_item",
    # C. action
    "turn_limit",
    "move_on_request",
    "untrusted_intent",
    "finish_request",
    "advance_not_allowed",
    "hint_unavailable",
    # D. response brief (REA-27; the last two REA-45)
    "untrusted_intent_brief",
    "changed_action_brief",
    "advance_brief",
]


class _Ours(BaseModel):
    # Built by the guard, and read back from ``turns.decision`` JSONB. Not
    # strict, so a stored phase string becomes a ``Phase`` again.
    model_config = ConfigDict(extra="forbid", frozen=True)


class GuardAdjustment(_Ours):
    """One change the guard made: ``original`` and ``applied`` are an action, a
    status, an item or message id, or ``None`` for something dropped."""

    rule: GuardRule
    original: str | None
    applied: str | None


class ApprovedAction(_Ours):
    action: ProposedAction
    # Set only for ``advance_phase``.
    exit_reason: TurnExitReason | None
    from_phase: Phase | None
    to_phase: Phase | None
    unmet_item_ids: list[str]
    # The updates that survived the coverage rules, in list order.
    coverage_updates: list[CoverageUpdate]
    # Set only for ``give_hint``, copied from the snapshot.
    hint_id: str | None
    hint_text: str | None
    focus_item_id: str | None
    # The decision's brief, or a fixed backend text (guard step D).
    response_brief: str


class TurnDecisionRecord(_Ours):
    """``turns.decision`` JSONB (D6), stored by the turn commit with
    ``decision_schema_version = DECISION_SCHEMA_VERSION`` (shape approved on
    2026-12-02, REA-23).

    Three parts kept apart, so an eval or the inspector can compare what the
    model proposed with what the backend approved, and see why they differ:

    * ``decision``: the model's parsed proposal, the assessment note included
      (stored, never shown to the candidate);
    * ``approved``: what the guards let through;
    * ``adjustments``: every change the guards made, in order.
    """

    decision: InterviewDecision
    approved: ApprovedAction
    adjustments: list[GuardAdjustment]
