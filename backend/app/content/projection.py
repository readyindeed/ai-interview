"""What each consumer may see of a scenario (M01 Technical Decisions D3).

``Scenario`` (loader) -> ``ScenarioSnapshot`` (stored per session, T04)
                      -> ``InterviewProjection`` (interviewer prompts)
                      -> ``ReportProjection`` (reports, M06)

Projections are built from the snapshot, never from live content, so a content
edit cannot change a running session. Each projection lists its fields
explicitly and forbids extra ones: a snapshot dict passed to
``InterviewProjection`` fails validation instead of carrying the reference
design, rubric or hints along.
"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict

from app.content.loader import Scenario
from app.content.schemas import (
    ContentHash,
    Hints,
    Markdown,
    Rubric,
    ScenarioMeta,
    SchemaVersion2,
)

# 2 since REA-16: the scenario carries ``phases`` and every hint its phase.
# Sessions stored with version 1 keep their snapshot unchanged but take no new
# turns (``session_outdated``, approved 2026-11-30).
SNAPSHOT_SCHEMA_VERSION: Literal[2] = 2


class _Projection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScenarioSnapshot(_Projection):
    """Every file of the scenario at session creation, for
    ``interview_sessions.scenario_snapshot`` (JSONB). Validate it again on read
    with ``ScenarioSnapshot.model_validate``.

    Frozen models of strings and tuples share no mutable state with the loaded
    scenario, and ``model_dump`` always returns fresh containers, so neither a
    content edit nor a change to a dumped dict reaches a snapshot.

    It does not carry the canary: leak checks on a stored snapshot find it in
    ``reference_design_markdown`` with ``loader.CANARY_PATTERN``.
    """

    snapshot_schema_version: SchemaVersion2 = SNAPSHOT_SCHEMA_VERSION
    scenario: ScenarioMeta
    content_hash: ContentHash
    problem_markdown: Markdown
    knowledge_markdown: Markdown
    rubric: Rubric
    hints: Hints
    reference_design_markdown: Markdown

    @classmethod
    def from_scenario(cls, scenario: Scenario) -> Self:
        return cls(
            scenario=scenario.meta,
            content_hash=scenario.content_hash,
            problem_markdown=scenario.problem_markdown,
            knowledge_markdown=scenario.knowledge_markdown,
            rubric=scenario.rubric,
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


class ReportProjection(_Projection):
    """Stub for M06 reports: the rubric and the reference design. M06 decides
    the final shape."""

    scenario_id: str
    scenario_version: int
    rubric: Rubric
    reference_design_markdown: str

    @classmethod
    def from_snapshot(cls, snapshot: ScenarioSnapshot) -> Self:
        return cls(
            scenario_id=snapshot.scenario.id,
            scenario_version=snapshot.scenario.version,
            rubric=snapshot.rubric,
            reference_design_markdown=snapshot.reference_design_markdown,
        )
