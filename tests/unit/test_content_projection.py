"""Snapshot and projections (M01 Technical Decisions D3, REA-25)."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.content.loader import CONTENT_DIR, Scenario, load_scenario
from app.content.projection import (
    SNAPSHOT_SCHEMA_VERSION,
    SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS,
    InterviewProjection,
    ReportProjection,
    ScenarioSnapshot,
    TurnProjection,
)
from tests.content_fixtures import SCENARIO_ID, copy_content, scenario_folder


@pytest.fixture
def scenario() -> Scenario:
    return load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)


def test_snapshot_holds_every_file(scenario: Scenario) -> None:
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    # 2 since REA-16 (phases and hint phases), 3 since REA-63 (constraints).
    assert snapshot.snapshot_schema_version == SNAPSHOT_SCHEMA_VERSION == 3
    assert snapshot.scenario.constraints == scenario.meta.constraints != ()
    assert snapshot.scenario == scenario.meta
    assert snapshot.content_hash == scenario.content_hash
    assert snapshot.problem_markdown == scenario.problem_markdown
    assert snapshot.knowledge_markdown == scenario.knowledge_markdown
    assert snapshot.rubric == scenario.rubric
    assert snapshot.hints == scenario.hints
    assert snapshot.reference_design_markdown == scenario.reference_design_markdown


def test_snapshot_round_trips_through_json(scenario: Scenario) -> None:
    """T04 stores the snapshot as JSONB and validates it again on read."""
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    data = snapshot.model_dump(mode="json")
    assert ScenarioSnapshot.model_validate(data) == snapshot


def test_snapshot_rejects_unknown_fields_and_versions(scenario: Scenario) -> None:
    data = ScenarioSnapshot.from_scenario(scenario).model_dump(mode="json")
    with pytest.raises(ValidationError):
        ScenarioSnapshot.model_validate({**data, "extra": 1})
    for bad_hash in ("nothex", "A" * 64, ""):
        with pytest.raises(ValidationError):
            ScenarioSnapshot.model_validate({**data, "content_hash": bad_hash})
    with pytest.raises(ValidationError):
        ScenarioSnapshot.model_validate({**data, "problem_markdown": "  "})
    # Version 1 (M01, before REA-16) is no longer a valid snapshot: such sessions
    # are refused new turns with session_outdated (tested in the integration suite).
    for version in (1, 4, True, 3.0, "3"):
        with pytest.raises(ValidationError):
            ScenarioSnapshot.model_validate({**data, "snapshot_schema_version": version})


def test_a_version_2_snapshot_still_reads_with_no_constraints(scenario: Scenario) -> None:
    """REA-63 (approved 2026-12-09): a version 2 snapshot, stored before the
    catalog existed, has no ``constraints`` key. It still validates, and reads as
    an empty catalog; its sessions keep taking turns."""
    data = ScenarioSnapshot.from_scenario(scenario).model_dump(mode="json")
    del data["scenario"]["constraints"]
    old = ScenarioSnapshot.model_validate({**data, "snapshot_schema_version": 2})
    assert old.snapshot_schema_version == 2
    assert old.scenario.constraints == ()
    assert TurnProjection.from_snapshot(old).constraints == ()
    assert frozenset({2, 3}) == SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS


def test_the_turn_projection_carries_the_constraint_catalog(scenario: Scenario) -> None:
    projection = TurnProjection.from_snapshot(ScenarioSnapshot.from_scenario(scenario))
    assert projection.constraints == scenario.meta.constraints
    assert projection.constraint("regional-outage") is not None
    assert projection.constraint("no-such-constraint") is None


def test_snapshot_is_unchanged_after_a_content_edit(tmp_path: Path) -> None:
    folder = scenario_folder(copy_content(tmp_path))
    snapshot = ScenarioSnapshot.from_scenario(load_scenario(folder))
    stored = snapshot.model_dump(mode="json")

    problem = folder / "problem.md"
    problem.write_text(problem.read_text(encoding="utf-8") + "\nA new line.\n", encoding="utf-8")
    rubric = folder / "rubric.yaml"
    rubric.write_text(
        rubric.read_text(encoding="utf-8").replace("weight: 1", "weight: 3", 1), encoding="utf-8"
    )
    edited = load_scenario(folder)

    assert edited.content_hash != snapshot.content_hash
    assert edited.problem_markdown != snapshot.problem_markdown
    assert snapshot.model_dump(mode="json") == stored


def test_snapshot_dump_is_a_copy(scenario: Scenario) -> None:
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    dumped = snapshot.model_dump(mode="json")
    dumped["rubric"]["criteria"][0]["title"] = "mutated"
    dumped["problem_markdown"] = "mutated"
    assert snapshot.rubric.criteria[0].title != "mutated"
    assert scenario.rubric.criteria[0].title != "mutated"
    assert snapshot.problem_markdown == scenario.problem_markdown


def test_interview_projection_has_only_problem_and_knowledge(scenario: Scenario) -> None:
    projection = InterviewProjection.from_snapshot(ScenarioSnapshot.from_scenario(scenario))
    assert set(InterviewProjection.model_fields) == {
        "scenario_id",
        "scenario_version",
        "title",
        "problem_markdown",
        "knowledge_markdown",
    }
    assert projection.scenario_id == SCENARIO_ID
    assert projection.scenario_version == scenario.meta.version
    assert projection.problem_markdown == scenario.problem_markdown
    assert projection.knowledge_markdown == scenario.knowledge_markdown


def test_interview_projection_never_contains_report_only_content(scenario: Scenario) -> None:
    projection = InterviewProjection.from_snapshot(ScenarioSnapshot.from_scenario(scenario))
    serialized = [projection.model_dump_json(), repr(projection), str(projection.model_dump())]
    forbidden = [scenario.reference_canary, "# Reference design: URL shortener"]
    forbidden += [c.description for c in scenario.rubric.criteria]
    forbidden += [h.text for h in scenario.hints.hints]
    for text in serialized:
        for value in forbidden:
            assert value not in text


def test_interview_projection_cannot_be_built_from_a_snapshot_dict(scenario: Scenario) -> None:
    """Pitfall from REA-25: no ``**dict`` path that would carry report-only data along."""
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    allowed = InterviewProjection.from_snapshot(snapshot).model_dump()
    # Every required field is present, so only extra="forbid" can reject these.
    for extra in ("rubric", "hints", "reference_design_markdown"):
        data = {**allowed, extra: snapshot.model_dump()[extra]}
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            InterviewProjection.model_validate(data)
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            InterviewProjection(**data)


def test_report_projection_carries_rubric_and_reference_design(scenario: Scenario) -> None:
    report = ReportProjection.from_snapshot(ScenarioSnapshot.from_scenario(scenario))
    assert report.rubric == scenario.rubric
    assert report.reference_design_markdown == scenario.reference_design_markdown
