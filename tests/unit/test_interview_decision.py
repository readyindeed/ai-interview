"""``InterviewDecision`` and ``ApprovedAction`` (M02 D3, D4; module spec §7, §8)."""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.interview.domain.decision import (
    DECISION_SCHEMA_VERSION,
    ApprovedAction,
    InterviewDecision,
    TurnDecisionRecord,
)
from app.interview.domain.guards import GuardState, guard
from app.interview.domain.phases import Phase
from app.interview.domain.state import DomainState
from tests.interview_domain_fixtures import decision, turn_scenario, update

FIELDS = {
    "intent",
    "proposed_action",
    "coverage_updates",
    "focus_item_id",
    "hint_level",
    "assessment_note",
    "response_brief",
}


def _valid() -> dict[str, Any]:
    return decision(coverage_updates=[update("core-functions", "met", "m1")]).model_dump(
        mode="json"
    )


def test_schema_version() -> None:
    assert DECISION_SCHEMA_VERSION == "decision.v1"


def test_a_valid_decision_parses_from_json() -> None:
    parsed = InterviewDecision.model_validate_json(json.dumps(_valid()))
    assert parsed.coverage_updates[0].evidence_message_ids == ["m1"]


@pytest.mark.parametrize("field", sorted(FIELDS))
def test_every_field_is_required(field: str) -> None:
    data = _valid()
    del data[field]
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps(data))


def test_unknown_fields_are_refused_at_every_level() -> None:
    data = _valid()
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps({**data, "reasoning": "..."}))
    data["coverage_updates"][0]["confidence"] = 1
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("intent", "chit_chat"),
        ("proposed_action", "end_interview"),
        ("hint_level", 3),
        ("hint_level", "1"),
        ("hint_level", True),
        ("focus_item_id", 5),
        ("response_brief", None),
        ("assessment_note", None),
    ],
)
def test_closed_values(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps({**_valid(), field: value}))


def test_the_coverage_status_is_closed() -> None:
    data = _valid()
    data["coverage_updates"][0]["status"] = "done"
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    ("field", "limit"),
    [("assessment_note", 300), ("response_brief", 500)],
)
def test_text_limits_fail_instead_of_truncating(field: str, limit: int) -> None:
    InterviewDecision.model_validate_json(json.dumps({**_valid(), field: "x" * limit}))
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps({**_valid(), field: "x" * (limit + 1)}))


def test_list_limits() -> None:
    data = _valid()
    data["coverage_updates"] = [update("a", "partial")] * 20
    InterviewDecision.model_validate_json(json.dumps(data))
    data["coverage_updates"] = [update("a", "partial")] * 21
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps(data))

    data["coverage_updates"] = [update("a", "met", *[f"m{i}" for i in range(10)])]
    InterviewDecision.model_validate_json(json.dumps(data))
    data["coverage_updates"] = [update("a", "met", *[f"m{i}" for i in range(11)])]
    with pytest.raises(ValidationError):
        InterviewDecision.model_validate_json(json.dumps(data))


def _properties(schema: dict[str, Any], name: str) -> dict[str, Any]:
    definition = schema if name == "InterviewDecision" else schema["$defs"][name]
    properties: dict[str, Any] = definition["properties"]
    assert definition["additionalProperties"] is False
    assert sorted(definition["required"]) == sorted(properties)
    return properties


def test_json_schema_is_strict_and_carries_the_limits() -> None:
    """D3 and the 2026-11-30 amendment: every field required, no extra fields,
    and the limits sent to the model in the schema too."""
    schema = InterviewDecision.model_json_schema()
    properties = _properties(schema, "InterviewDecision")
    assert set(properties) == FIELDS
    assert properties["assessment_note"]["maxLength"] == 300
    assert properties["response_brief"]["maxLength"] == 500
    assert properties["coverage_updates"]["maxItems"] == 20
    hint_level = schema["$defs"][properties["hint_level"]["$ref"].rpartition("/")[2]]
    assert hint_level == {"enum": [0, 1, 2], "type": "integer"}
    update_properties = _properties(schema, "CoverageUpdate")
    assert update_properties["evidence_message_ids"]["maxItems"] == 10
    assert not {"reasoning", "chain_of_thought", "thoughts"} & set(properties)


def test_approved_action_fields() -> None:
    assert set(ApprovedAction.model_fields) == {
        "action",
        "exit_reason",
        "from_phase",
        "to_phase",
        "unmet_item_ids",
        "coverage_updates",
        "hint_id",
        "hint_text",
        "focus_item_id",
        "response_brief",
    }


def test_the_turn_decision_record_round_trips_through_json() -> None:
    """``turns.decision`` (D6, REA-23): stored as JSON, read back as the same
    record, the phase strings becoming ``Phase`` values again."""
    snap = turn_scenario()
    proposed = decision(intent="move_on_request", proposed_action="advance_phase")
    state = GuardState(
        current_phase=Phase.PROBLEM_INTRODUCTION,
        phase_turn_count=0,
        domain_state=DomainState(),
        candidate_message_ids=frozenset(),
    )
    guarded = guard(proposed, state, snap)
    record = TurnDecisionRecord(
        decision=proposed, approved=guarded.approved, adjustments=list(guarded.adjustments)
    )
    stored = json.loads(json.dumps(record.model_dump(mode="json")))
    assert set(stored) == {"decision", "approved", "adjustments"}
    assert stored["approved"]["to_phase"] == "requirements_clarification"
    assert TurnDecisionRecord.model_validate(stored) == record
