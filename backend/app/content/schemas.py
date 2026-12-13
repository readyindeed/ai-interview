"""Pydantic models for the YAML files of a scenario (M01 Technical Decisions D3).

Every model forbids unknown fields and is frozen. Validation is strict: YAML
already produces real ints and strings, so ``version: '1'`` is an error, not a
silent conversion.

REA-16 (M02) adds what the structured interview needs, specified in
``docs/development/modules/interview.md``:

* ``scenario.yaml`` schema version 2 has ``phases``: per interview phase, a
  coverage checklist and optional ``max_turns`` / ``soft_target_s`` overrides
  of the M02 D5 defaults;
* every hint names the one phase it may be given in (M02 D4).

The checklist decides when a phase may end. It is not a scoring rubric.

REA-63 (M05 D9) adds an optional ``constraints:`` list to ``scenario.yaml``:
predefined events the decision model may introduce in Deep Dive with the
``add_constraint`` tool. A missing key is an empty list, so the file's schema
version stays 2.

REA-21 (M06 D2, A3) gives ``rubric.yaml`` its report format: every criterion has
a phase, an integer weight and five score anchors
(``docs/development/modules/reports.md``). The M01 format stays as ``RubricV1``,
only to read snapshots stored before that.

REA-83 (M07 A6) makes ``scenario.yaml`` schema version 3: it records who wrote
the scenario (``authors``) and who reviewed it (``reviewed_by``). These say
where the content comes from; they never change an interview, so the loader
keeps them out of ``ScenarioMeta`` and out of the session snapshot. Stored
snapshots keep ``schema_version: 2`` in their meta and stay valid.
"""

from typing import Annotated, Any, Literal, Self, get_args

from pydantic import (
    AfterValidator,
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


def exact_int(value: Any) -> Any:
    """``Literal[1]`` alone also accepts ``True`` and ``1.0``, which equal 1 in Python."""
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


# Schema versions are compared by value, so only a real int is accepted.
# ``ScenarioMeta`` is stored in every session snapshot: version 2 is what
# snapshots made before REA-83 hold; content files are version 3.
ScenarioSchemaVersion = Annotated[Literal[2, 3], BeforeValidator(exact_int)]
ScenarioFileSchemaVersion = Annotated[Literal[3], BeforeValidator(exact_int)]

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


# M05 D9. The same rule as the tool argument ``app.interview.tools.contracts.ConstraintId``
# (a test keeps them equal; content does not import the interview module).
# ``[a-z0-9]``, never ``\w``: that matches non-ASCII characters too.
CONSTRAINT_ID_PATTERN = r"^[a-z0-9_-]{1,64}$"
MAX_CONSTRAINT_TITLE_CHARS = 80
MAX_CONSTRAINT_CANDIDATE_TEXT_CHARS = 600
MAX_CONSTRAINT_INTERVIEWER_NOTE_CHARS = 400


ConstraintTitle = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CONSTRAINT_TITLE_CHARS),
]
ConstraintCandidateText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=MAX_CONSTRAINT_CANDIDATE_TEXT_CHARS
    ),
]
ConstraintInterviewerNote = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=MAX_CONSTRAINT_INTERVIEWER_NOTE_CHARS
    ),
]


class ScenarioConstraint(ContentModel):
    """One predefined constraint (M05 D9).

    * ``candidate_text`` is what the interviewer tells the candidate when the
      constraint is introduced; the response call sees it with the ``title``.
    * ``interviewer_note`` is for the decision call only, never the response.
    * ``related_checklist_ids`` name checklist items of this scenario that the
      constraint probes (checked by ``ScenarioMeta``).
    """

    id: Annotated[str, StringConstraints(pattern=CONSTRAINT_ID_PATTERN)]
    title: ConstraintTitle
    candidate_text: ConstraintCandidateText
    interviewer_note: ConstraintInterviewerNote
    related_checklist_ids: Annotated[tuple[Slug, ...], Field(strict=False)] = ()

    @field_validator("related_checklist_ids")
    @classmethod
    def _unique_related(cls, ids: tuple[str, ...]) -> tuple[str, ...]:
        _require_unique_ids(list(ids))
        return ids


class ScenarioMeta(ContentModel):
    """What a session snapshot keeps of ``scenario.yaml``: everything but the
    authorship fields. ``id`` must equal the folder name (checked by the loader)."""

    schema_version: ScenarioSchemaVersion
    id: Slug
    version: Annotated[int, Field(ge=1)]
    title: NonEmptyText
    summary: NonEmptyText
    difficulty: Difficulty
    phases: PhaseConfigs
    # M05 D9: absent means no constraints.
    constraints: Annotated[tuple[ScenarioConstraint, ...], Field(strict=False)] = ()

    @model_validator(mode="after")
    def _valid_constraints(self) -> Self:
        _require_unique_ids([c.id for c in self.constraints])
        known = {
            item.id for phase in INTERVIEW_PHASES for item in self.phases.for_phase(phase).checklist
        }
        unknown = sorted(
            {i for c in self.constraints for i in c.related_checklist_ids if i not in known}
        )
        if unknown:
            raise ValueError(f"constraints: unknown checklist ids: {', '.join(unknown)}")
        return self


def _unique_handles(handles: tuple[str, ...]) -> tuple[str, ...]:
    _require_unique_ids(list(handles))
    return handles


# GitHub-style handles, never an email address or a full name: at least one,
# each named once.
AuthorHandles = Annotated[
    tuple[
        Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=39)],
        ...,
    ],
    Field(min_length=1, strict=False),
    AfterValidator(_unique_handles),
]


class ScenarioAuthorship(ContentModel):
    """Who wrote a scenario and who reviewed its correctness and originality
    (REA-83). An agent may draft content; a human reviewer is named here."""

    authors: AuthorHandles
    reviewed_by: AuthorHandles


class ScenarioFile(ScenarioMeta):
    """``scenario.yaml`` as written on disk (schema version 3). The loader
    splits it into ``ScenarioMeta`` and ``ScenarioAuthorship``."""

    schema_version: ScenarioFileSchemaVersion
    authors: AuthorHandles
    reviewed_by: AuthorHandles

    def split(self) -> tuple[ScenarioMeta, ScenarioAuthorship]:
        meta = ScenarioMeta.model_validate(
            {name: getattr(self, name) for name in ScenarioMeta.model_fields}
        )
        authorship = ScenarioAuthorship(authors=self.authors, reviewed_by=self.reviewed_by)
        return meta, authorship


MAX_SCORE = 4


class RubricScale(ContentModel):
    """The one score scale there is, written out in ``rubric.yaml`` for its readers."""

    min: Annotated[Literal[0], BeforeValidator(exact_int)]
    max: Annotated[Literal[4], BeforeValidator(exact_int)]


# Strings, quoted in YAML: the snapshot is stored as JSONB, whose keys are always
# strings, and a strict integer key would not load again.
AnchorKey = Literal["0", "1", "2", "3", "4"]
ANCHOR_KEYS: tuple[AnchorKey, ...] = get_args(AnchorKey)


class RubricCriterion(ContentModel):
    """One scored criterion. Coverage is never a criterion (M06 D5)."""

    id: Slug
    phase: InterviewPhase
    kind: Literal["performance"]
    title: NonEmptyText
    description: NonEmptyText
    weight: Annotated[int, Field(ge=1, le=5)]
    anchors: dict[AnchorKey, NonEmptyText]
    # strict=False only lets the YAML list become a tuple; each item stays strict.
    evidence_hints: Annotated[tuple[NonEmptyText, ...], Field(strict=False)]
    alternatives_note: NonEmptyText

    @field_validator("anchors")
    @classmethod
    def _every_score_has_an_anchor(cls, anchors: dict[AnchorKey, str]) -> dict[AnchorKey, str]:
        missing = [key for key in ANCHOR_KEYS if key not in anchors]
        if missing:
            raise ValueError(f"missing anchors: {', '.join(missing)}")
        return {key: anchors[key] for key in ANCHOR_KEYS}  # lowest score first


class Rubric(ContentModel):
    """``rubric.yaml``. ``scenario_id`` must equal the scenario's id (checked by the
    loader)."""

    schema_version: Annotated[Literal[1], BeforeValidator(exact_int)]
    rubric_version: PositiveInt
    scenario_id: Slug
    scale: RubricScale
    criteria: Annotated[tuple[RubricCriterion, ...], Field(min_length=1, strict=False)]

    @field_validator("criteria")
    @classmethod
    def _unique_ids(cls, criteria: tuple[RubricCriterion, ...]) -> tuple[RubricCriterion, ...]:
        _require_unique_ids([c.id for c in criteria])
        return criteria


class RubricCriterionV1(ContentModel):
    id: Slug
    title: NonEmptyText
    description: NonEmptyText
    weight: Annotated[float, Field(gt=0)]


class RubricV1(ContentModel):
    """The M01 rubric, in snapshots of version 2 and 3 only. Nothing scores it."""

    criteria: Annotated[tuple[RubricCriterionV1, ...], Field(min_length=1, strict=False)]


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
