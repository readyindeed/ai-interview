"""Snapshot and projections (M01 Technical Decisions D3, REA-25)."""

import json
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
from app.content.schemas import Rubric, RubricV1
from tests.content_fixtures import RUBRIC_V1, SCENARIO_ID, copy_content, scenario_folder


@pytest.fixture
def scenario() -> Scenario:
    return load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)


def test_snapshot_holds_every_file(scenario: Scenario) -> None:
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    # 2 since REA-16 (phases and hint phases), 3 since REA-63 (constraints),
    # 4 since REA-21 (anchored rubric).
    assert snapshot.snapshot_schema_version == SNAPSHOT_SCHEMA_VERSION == 4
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
    restored = ScenarioSnapshot.model_validate(json.loads(json.dumps(data)))
    assert restored == snapshot
    assert isinstance(restored.rubric, Rubric)
    for criterion, original in zip(restored.rubric.criteria, scenario.rubric.criteria, strict=True):
        assert criterion.anchors == original.anchors
        assert list(criterion.anchors) == ["0", "1", "2", "3", "4"]


@pytest.mark.parametrize("version", [2, 3])
def test_an_older_snapshot_keeps_the_m01_rubric(scenario: Scenario, version: int) -> None:
    """M06 A2, A3: stored v2 and v3 snapshots still load, and are never converted."""
    data = ScenarioSnapshot.from_scenario(scenario).model_dump(mode="json")
    stored = {**data, "snapshot_schema_version": version, "rubric": RUBRIC_V1}
    old = ScenarioSnapshot.model_validate(json.loads(json.dumps(stored)))
    assert isinstance(old.rubric, RubricV1)
    assert old.model_dump(mode="json") == stored
    with pytest.raises(ValueError, match="snapshot version 4"):
        ReportProjection.from_snapshot(old)


def test_the_rubric_must_match_the_snapshot_version(scenario: Scenario) -> None:
    data = ScenarioSnapshot.from_scenario(scenario).model_dump(mode="json")
    with pytest.raises(ValidationError, match="rubric does not match"):
        ScenarioSnapshot.model_validate({**data, "rubric": RUBRIC_V1})
    with pytest.raises(ValidationError, match="rubric does not match"):
        ScenarioSnapshot.model_validate({**data, "snapshot_schema_version": 3})


def test_the_snapshot_does_not_share_its_anchors(scenario: Scenario) -> None:
    """Anchors are a dict, the one mutable value inside the frozen models."""
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    assert isinstance(snapshot.rubric, Rubric)
    snapshot.rubric.criteria[0].anchors["0"] = "mutated"
    assert scenario.rubric.criteria[0].anchors["0"] != "mutated"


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
    for version in (1, 5, True, 4.0, "4"):
        with pytest.raises(ValidationError):
            ScenarioSnapshot.model_validate({**data, "snapshot_schema_version": version})


def test_a_version_2_snapshot_still_reads_with_no_constraints(scenario: Scenario) -> None:
    """REA-63 (approved 2026-12-09): a version 2 snapshot, stored before the
    catalog existed, has no ``constraints`` key. It still validates, and reads as
    an empty catalog; its sessions keep taking turns."""
    data = ScenarioSnapshot.from_scenario(scenario).model_dump(mode="json")
    del data["scenario"]["constraints"]
    old = ScenarioSnapshot.model_validate(
        {**data, "snapshot_schema_version": 2, "rubric": RUBRIC_V1}
    )
    assert old.snapshot_schema_version == 2
    assert old.scenario.constraints == ()
    assert TurnProjection.from_snapshot(old).constraints == ()
    assert frozenset({2, 3, 4}) == SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS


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
        rubric.read_text(encoding="utf-8").replace("weight: 2", "weight: 3", 1), encoding="utf-8"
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
    assert set(ReportProjection.model_fields) == {
        "scenario_id",
        "scenario_version",
        "title",
        "phases",
        "constraints",
        "problem_markdown",
        "rubric",
        "rubric_version",
        "knowledge_markdown",
        "reference_design_markdown",
    }
    assert report.rubric == scenario.rubric
    assert report.rubric_version == scenario.rubric.rubric_version
    assert report.knowledge_markdown == scenario.knowledge_markdown
    assert report.reference_design_markdown == scenario.reference_design_markdown


def test_only_the_report_projection_carries_the_reference_design(scenario: Scenario) -> None:
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    for projection in (InterviewProjection, TurnProjection):
        assert scenario.reference_canary not in projection.from_snapshot(snapshot).model_dump_json()
    report = ReportProjection.from_snapshot(snapshot)
    assert scenario.reference_canary in report.model_dump_json()


def test_the_snapshot_has_no_authorship(scenario: Scenario) -> None:
    """REA-83: ``authors`` and ``reviewed_by`` never change an interview, so the
    snapshot does not store them and keeps snapshot schema version 4."""
    data = ScenarioSnapshot.from_scenario(scenario).model_dump(mode="json")
    assert data["snapshot_schema_version"] == 4
    assert data["scenario"]["schema_version"] == 3
    assert "authors" not in data["scenario"]
    assert "reviewed_by" not in data["scenario"]


def test_a_snapshot_stored_before_rea83_still_validates(scenario: Scenario) -> None:
    data = ScenarioSnapshot.from_scenario(scenario).model_dump(mode="json")
    data["scenario"]["schema_version"] = 2
    old = ScenarioSnapshot.model_validate(data)
    assert old.scenario.schema_version == 2
    with pytest.raises(ValidationError):
        ScenarioSnapshot.model_validate(
            {**data, "scenario": {**data["scenario"], "authors": ["x"]}}
        )
