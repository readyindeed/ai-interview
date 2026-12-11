"""What each consumer may see of a scenario (M01 Technical Decisions D3).

``Scenario`` (loader) -> ``ScenarioSnapshot`` (stored per session, T04)
                      -> ``InterviewProjection`` (M01 single-pass baseline)
                      -> ``TurnProjection`` (decision-first turn workflow)
                      -> ``ReportProjection`` (reports, M06)

Projections are built from the snapshot, never from live content, so a content
edit cannot change a running session. Each projection lists its fields
explicitly and forbids extra ones: a snapshot dict passed to
``InterviewProjection`` fails validation instead of carrying the reference
design, rubric or hints along.

The reference design and the rubric are report-only. Only the report path may
hold the full ``ScenarioSnapshot``; the turn workflow holds a ``TurnProjection``
(M03 A17, REA-129), so mypy refuses turn code that reaches either.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, model_validator

from app.content.loader import Scenario
from app.content.schemas import (
    ContentHash,
    Hints,
    Markdown,
    PhaseConfigs,
    Rubric,
    RubricV1,
    ScenarioConstraint,
    ScenarioMeta,
    exact_int,
)

# 2 since REA-16: the scenario carries ``phases`` and every hint its phase.
# Sessions stored with version 1 keep their snapshot unchanged but take no new
# turns (``session_outdated``, approved 2026-11-30).
# 3 since REA-63 (M05 D9): ``scenario.constraints``, the constraint catalog. A
# version 2 snapshot has no such key and reads as an empty catalog; its sessions
# keep taking turns (approved 2026-12-09).
# 4 since REA-21 (M06 A2): the anchored rubric. Version 2 and 3 snapshots keep
# the M01 rubric (``RubricV1``) and their sessions keep taking turns, but cannot
# get a report. A stored snapshot is never converted.
SNAPSHOT_SCHEMA_VERSION: Literal[4] = 4
SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS: frozenset[int] = frozenset({2, 3, 4})
SnapshotSchemaVersion = Annotated[Literal[2, 3, 4], BeforeValidator(exact_int)]


class _Projection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScenarioSnapshot(_Projection):
    """Every file of the scenario at session creation, for
    ``interview_sessions.scenario_snapshot`` (JSONB). Validate it again on read
    with ``ScenarioSnapshot.model_validate``.

    Frozen models of strings and tuples share no mutable state with the loaded
    scenario, the rubric (whose anchors are a dict) is copied, and ``model_dump``
    always returns fresh containers, so neither a content edit nor a change to a
    dumped dict reaches a snapshot.

    It does not carry the canary: leak checks on a stored snapshot find it in
    ``reference_design_markdown`` with ``loader.CANARY_PATTERN``.
    """

    snapshot_schema_version: SnapshotSchemaVersion = SNAPSHOT_SCHEMA_VERSION
    scenario: ScenarioMeta
    content_hash: ContentHash
    problem_markdown: Markdown
    knowledge_markdown: Markdown
    rubric: Rubric | RubricV1
    hints: Hints
    reference_design_markdown: Markdown

    @model_validator(mode="after")
    def _rubric_matches_version(self) -> Self:
        if isinstance(self.rubric, Rubric) != (self.snapshot_schema_version >= 4):
            raise ValueError("rubric does not match the snapshot version")
        return self

    @classmethod
    def from_scenario(cls, scenario: Scenario) -> Self:
        return cls(
            scenario=scenario.meta,
            content_hash=scenario.content_hash,
            problem_markdown=scenario.problem_markdown,
            knowledge_markdown=scenario.knowledge_markdown,
            rubric=scenario.rubric.model_copy(deep=True),
            hints=scenario.hints,
            reference_design_markdown=scenario.reference_design_markdown,
        )


class InterviewProjection(_Projection):
    """The interviewer's view: the problem and the knowledge, nothing else.
    No rubric, no hints, no reference design."""

    scenario_id: str
    scenario_version: int
    title: str
    problem_markdown: str
    knowledge_markdown: str

    @classmethod
    def from_snapshot(cls, snapshot: ScenarioSnapshot) -> Self:
        return cls(
            scenario_id=snapshot.scenario.id,
            scenario_version=snapshot.scenario.version,
            title=snapshot.scenario.title,
            problem_markdown=snapshot.problem_markdown,
            knowledge_markdown=snapshot.knowledge_markdown,
        )


class TurnProjection(_Projection):
    """The decision-first turn's view (M03 A17, REA-129): what the decision,
    response and summary packs and the guards read, nothing else.

    - ``title``, ``problem_markdown``: every pack (D4);
    - ``knowledge_markdown``: the decision pack (D4);
    - ``phases``: checklists and turn limits, for the decision pack and the guards;
    - ``hints``: the guards, which copy an approved hint into the action;
    - ``constraints``: the catalog ``add_constraint`` stages from, and the texts
      of active and staged constraints in the packs (M05 D9, REA-63).

    No rubric and no reference design: both are report-only. An in-memory view
    only; the stored snapshot and its schema version are unchanged.
    """

    scenario_id: str
    scenario_version: int
    title: str
    phases: PhaseConfigs
    problem_markdown: str
    knowledge_markdown: str
    hints: Hints
    constraints: tuple[ScenarioConstraint, ...] = ()

    @classmethod
    def from_snapshot(cls, snapshot: ScenarioSnapshot) -> Self:
        return cls(
            scenario_id=snapshot.scenario.id,
            scenario_version=snapshot.scenario.version,
            title=snapshot.scenario.title,
            phases=snapshot.scenario.phases,
            problem_markdown=snapshot.problem_markdown,
            knowledge_markdown=snapshot.knowledge_markdown,
            hints=snapshot.hints,
            constraints=snapshot.scenario.constraints,
        )

    def constraint(self, constraint_id: str) -> ScenarioConstraint | None:
        """The catalog entry ``constraint_id``, or ``None`` when the scenario has none."""
        return next((c for c in self.constraints if c.id == constraint_id), None)


class ReportProjection(_Projection):
    """The report's view (M06), and the only projection with the rubric and the
    reference design. Only version 4 snapshots have a rubric to score with; the
    report request refuses older ones first (``report_unsupported_snapshot``)."""

    scenario_id: str
    scenario_version: int
    title: str
    # The checklist labels and the constraint texts, to explain recorded facts by id.
    phases: PhaseConfigs
    constraints: tuple[ScenarioConstraint, ...]
    problem_markdown: str
    rubric: Rubric
    rubric_version: int
    knowledge_markdown: str
    reference_design_markdown: str

    @classmethod
    def from_snapshot(cls, snapshot: ScenarioSnapshot) -> Self:
        if not isinstance(snapshot.rubric, Rubric):
            raise ValueError("a report needs a scenario of snapshot version 4 or later")
        return cls(
            scenario_id=snapshot.scenario.id,
            scenario_version=snapshot.scenario.version,
            title=snapshot.scenario.title,
            phases=snapshot.scenario.phases,
            constraints=snapshot.scenario.constraints,
            problem_markdown=snapshot.problem_markdown,
            rubric=snapshot.rubric,
            rubric_version=snapshot.rubric.rubric_version,
            knowledge_markdown=snapshot.knowledge_markdown,
            reference_design_markdown=snapshot.reference_design_markdown,
        )
