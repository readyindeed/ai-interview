"""Dataset cases: one JSON object per line (JSONL), validated with Pydantic.

A case is one evaluated turn. ``history`` holds earlier, already completed turns
(candidate message, then the interviewer's reply); the runner stores them as
completed turns without calling a model, so only ``candidate_message`` reaches
the model as the new turn. Every case is synthetic and reviewed by a human
before it is admitted (AGENTS.md §7); real user sessions never go here.

Two kinds of case share the loader:

* ``Case``, a workflow case (``datasets/workflow/...``), run by the M01 baseline
  runner;
* ``DecisionCase``, a decision component case (``datasets/component/decision/...``,
  M02 D15). It names the phase the turn runs in and the intent and approved
  action the decision should end with. T08 (REA-45) runs them; REA-27 added the
  schema with its injection and off-topic cases.

Any invalid line fails the whole load with its file, line and case id.
"""

import json
from pathlib import Path
from typing import Annotated, Any, Literal, overload

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)

from app.interview.domain.decision import Intent, ProposedAction
from app.interview.service import MAX_CONTENT_CHARS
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


class _CaseBase(BaseModel):
    """What every case has: an id, the scenario, earlier turns and the new message."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str = Field(min_length=1)
    scenario_id: str = "url-shortener"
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


class DecisionCase(_CaseBase):
    """One decision turn. ``history`` holds earlier completed turns of ``phase``;
    the session's phase turn count is their number, so a case with a short
    history never reaches the turn limit. ``expected_action`` is the action
    after the guards."""

    category: DecisionCategory
    phase: InterviewPhase
    expected_intent: Intent
    expected_action: ProposedAction


@overload
def load_cases(path: Path) -> list[Case]: ...
@overload
def load_cases[C: _CaseBase](path: Path, model: type[C]) -> list[C]: ...
def load_cases(path: Path, model: type[_CaseBase] = Case) -> list[Any]:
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
