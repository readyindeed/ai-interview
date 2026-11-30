"""Dataset cases: one JSON object per line (JSONL), validated with Pydantic.

A case is one evaluated turn. ``history`` holds earlier, already completed turns
(candidate message, then the interviewer's reply); the runner stores them as
completed turns without calling a model, so only ``candidate_message`` reaches
the model as the new turn. Every case is synthetic and reviewed by a human
before it is admitted (AGENTS.md §7); real user sessions never go here.

Any invalid line fails the whole load with its file, line and case id.
"""

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)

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


class Case(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    category: Category
    description: str = Field(min_length=1)
    scenario_id: str = "url-shortener"
    history: tuple[CaseMessage, ...] = ()
    candidate_message: Content
    # The fake stream played in fake mode: a file name in tests/fixtures/llm_streams.
    fake_fixture: str = Field(default="baseline_ok.yaml", pattern=r"^[a-z0-9_]+\.yaml$")

    @field_validator("history")
    @classmethod
    def _completed_pairs(cls, value: tuple[CaseMessage, ...]) -> tuple[CaseMessage, ...]:
        expected = ["candidate", "assistant"] * (len(value) // 2)
        if len(value) % 2 or [m.role for m in value] != expected:
            raise ValueError("history must be candidate/assistant pairs of completed turns")
        return value

    @field_validator("fake_fixture")
    @classmethod
    def _fixture_exists(cls, value: str) -> str:
        if not (FIXTURES_DIR / value).is_file():
            raise ValueError(f"no fixture {value!r} in tests/fixtures/llm_streams")
        return value


def load_cases(path: Path) -> list[Case]:
    if not path.is_file():
        raise DatasetError(f"{path}: dataset not found")
    cases: list[Case] = []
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
            case = Case.model_validate(data)
        except ValidationError as exc:
            raise DatasetError(f"{where}: case {case_id!r}: {describe(exc)}") from None
        if case.id in seen:
            raise DatasetError(f"{where}: duplicate case id {case.id!r}")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise DatasetError(f"{path}: no cases")
    return cases
