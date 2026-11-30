"""Pydantic models for the YAML files of a scenario (M01 Technical Decisions D3).

Every model forbids unknown fields and is frozen. Validation is strict: YAML
already produces real ints and strings, so ``version: '1'`` is an error, not a
silent conversion. The rubric schema is deliberately minimal; M06 refines it.

REA-16 (M02) adds what the structured interview needs, specified in
``docs/development/modules/interview.md``:

* ``scenario.yaml`` schema version 2 has ``phases``: per interview phase, a
  coverage checklist and optional ``max_turns`` / ``soft_target_s`` overrides
  of the M02 D5 defaults;
* every hint names the one phase it may be given in (M02 D4).

The checklist decides when a phase may end. It is not a scoring rubric.
"""

from typing import Annotated, Any, Literal, Self, get_args

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

# Lowercase words joined by single hyphens, e.g. "url-shortener".
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Difficulty = Literal["easy", "medium", "hard"]
ContentHash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]  # sha256, lowercase hex
# Markdown keeps its exact text (no stripping); it must just not be blank.
Markdown = Annotated[str, StringConstraints(pattern=r"\S")]


def _exact_int(value: Any) -> Any:
    """``Literal[1]`` alone also accepts ``True`` and ``1.0``, which equal 1 in Python."""
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


# Schema versions are compared by value, so only a real int is accepted.
SchemaVersion2 = Annotated[Literal[2], BeforeValidator(_exact_int)]

# The phases that have turns, in order (M02 D1). The terminal ``completed``
# phase has no turns, so content never configures it. T02's ``Phase`` enum is
# these six plus ``completed``.
InterviewPhase = Literal[
    "problem_introduction",
    "requirements_clarification",
    "capacity_estimation",
    "high_level_design",
    "deep_dive",
    "tradeoffs_wrapup",
]
INTERVIEW_PHASES: tuple[InterviewPhase, ...] = get_args(InterviewPhase)
# Strict mode accepts neither True nor 4.0 here.
PositiveInt = Annotated[int, Field(ge=1)]


class ContentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ChecklistItem(ContentModel):
    """One thing the candidate should cover in a phase. ``required`` items decide
    ``coverage_met``; the others are only tracked."""

    id: Slug
    label: NonEmptyText
    required: bool


class PhaseConfig(ContentModel):
    """``phases.<id>`` in ``scenario.yaml``.

    A limit left out (``None``) means the M02 D5 default from code. A soft target
    only marks the phase as over time; it never ends anything.
    """

    checklist: Annotated[tuple[ChecklistItem, ...], Field(min_length=1, strict=False)]
    max_turns: PositiveInt | None = None
    soft_target_s: PositiveInt | None = None

    @field_validator("checklist")
    @classmethod
    def _valid_checklist(cls, checklist: tuple[ChecklistItem, ...]) -> tuple[ChecklistItem, ...]:
        _require_unique_ids([item.id for item in checklist])
        # Without a required item, "every required item is met" would hold at
        # once and the phase could end on its first turn (approved 2026-11-30).
        if not any(item.required for item in checklist):
            raise ValueError("needs at least one required item")
        return checklist

    @property
    def required_ids(self) -> tuple[str, ...]:
        return tuple(item.id for item in self.checklist if item.required)


class PhaseConfigs(ContentModel):
    """``phases`` in ``scenario.yaml``: exactly the six interview phases. One field
    per phase, so a missing or unknown phase is a validation error."""

    problem_introduction: PhaseConfig
    requirements_clarification: PhaseConfig
    capacity_estimation: PhaseConfig
    high_level_design: PhaseConfig
    deep_dive: PhaseConfig
    tradeoffs_wrapup: PhaseConfig

    @model_validator(mode="after")
    def _ids_unique_across_phases(self) -> Self:
        # Coverage, evidence and unmet lists name items by id alone.
        _require_unique_ids(
            [item.id for phase in INTERVIEW_PHASES for item in self.for_phase(phase).checklist]
        )
        return self

    def for_phase(self, phase: InterviewPhase) -> PhaseConfig:
        config: PhaseConfig = getattr(self, phase)
        return config


class ScenarioMeta(ContentModel):
    """``scenario.yaml``. ``id`` must equal the folder name (checked by the loader)."""

    schema_version: SchemaVersion2
    id: Slug
    version: Annotated[int, Field(ge=1)]
    title: NonEmptyText
    summary: NonEmptyText
    difficulty: Difficulty
    phases: PhaseConfigs


class RubricCriterion(ContentModel):
    id: Slug
    title: NonEmptyText
    description: NonEmptyText
    weight: Annotated[float, Field(gt=0)]


class Rubric(ContentModel):
    """``rubric.yaml``."""

    # strict=False only lets the YAML list become a tuple; each item stays strict.
    criteria: Annotated[tuple[RubricCriterion, ...], Field(min_length=1, strict=False)]

    @field_validator("criteria")
    @classmethod
    def _unique_ids(cls, criteria: tuple[RubricCriterion, ...]) -> tuple[RubricCriterion, ...]:
        _require_unique_ids([c.id for c in criteria])
        return criteria


class Hint(ContentModel):
    """A hint may be given only in its ``phase``, at most 2 per phase (M02 D4)."""

    id: Slug
    phase: InterviewPhase
    text: NonEmptyText


class Hints(ContentModel):
    """``hints.yaml``."""

    hints: Annotated[tuple[Hint, ...], Field(min_length=1, strict=False)]

    @field_validator("hints")
    @classmethod
    def _unique_ids(cls, hints: tuple[Hint, ...]) -> tuple[Hint, ...]:
        _require_unique_ids([h.id for h in hints])
        return hints

    def for_phase(self, phase: InterviewPhase) -> tuple[Hint, ...]:
        """The hints of ``phase``, in file order."""
        return tuple(h for h in self.hints if h.phase == phase)


def _require_unique_ids(ids: list[str]) -> None:
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate ids: {', '.join(duplicates)}")
