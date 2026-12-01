"""``DomainState`` and ``SessionStateView`` (M02 D5, D6, D12; module spec §4, §6, §11)."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.interview.domain.decision import ApprovedAction, CoverageUpdate
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase
from app.interview.domain.state import (
    DomainState,
    active_ms,
    build_state_view,
    unmet_required_ids,
)
from tests.interview_domain_fixtures import snapshot

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
REQS = Phase.REQUIREMENTS_CLARIFICATION


# --- DomainState -------------------------------------------------------------------------------


def test_empty_state() -> None:
    assert DomainState().model_dump(mode="json") == {
        "schema_version": "state.v1",
        "coverage": {},
        "hints_used": {},
    }


@pytest.mark.parametrize(
    "data",
    [
        {"schema_version": "state.v2", "coverage": {}, "hints_used": {}},
        {"coverage": {"completed": {}}},
        {"coverage": {"deep_dive": {"caching": "done"}}},
        {"hints_used": {"deep_dive": -1}},
        {"unknown": 1},
    ],
)
def test_invalid_state_is_refused(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DomainState.model_validate(data)


def test_absent_items_are_not_met_and_absent_hints_are_zero() -> None:
    state = DomainState()
    assert state.statuses(REQS) == {}
    assert state.status(REQS, "core-functions") == "not_met"
    assert state.hints_used_in(REQS) == 0


def _approved(**fields: object) -> ApprovedAction:
    values: dict[str, object] = {
        "action": "ask_question",
        "exit_reason": None,
        "from_phase": None,
        "to_phase": None,
        "unmet_item_ids": [],
        "coverage_updates": [],
        "hint_id": None,
        "hint_text": None,
        "focus_item_id": None,
        "response_brief": "brief",
    }
    values.update(fields)
    return ApprovedAction.model_validate(values)


def test_after_turn_applies_coverage_and_hints_of_the_phase() -> None:
    before = DomainState.model_validate(
        {"coverage": {"problem_introduction": {"restates-the-problem": "met"}}}
    )
    updates = [
        CoverageUpdate(item_id="core-functions", status="partial", evidence_message_ids=[]),
        CoverageUpdate(item_id="core-functions", status="met", evidence_message_ids=["m"]),
    ]
    after = before.after_turn(
        REQS,
        _approved(action="give_hint", coverage_updates=updates, hint_id="h", hint_text="t"),
    )
    assert after.coverage == {
        "problem_introduction": {"restates-the-problem": "met"},
        "requirements_clarification": {"core-functions": "met"},
    }
    assert after.hints_used == {"requirements_clarification": 1}
    assert before.hints_used == {}  # not changed in place


def test_after_turn_without_a_hint_keeps_the_count() -> None:
    assert DomainState().after_turn(REQS, _approved()).hints_used == {}


def test_unmet_required_ids_in_checklist_order() -> None:
    config = snapshot().scenario.phases.for_phase("capacity_estimation")
    # key-space is optional: never listed as unmet.
    assert unmet_required_ids(config, {"read-rate": "met", "write-rate": "partial"}) == [
        "write-rate",
        "storage-growth",
    ]
    assert (
        unmet_required_ids(
            config, {"write-rate": "met", "read-rate": "met", "storage-growth": "met"}
        )
        == []
    )


# --- Active time --------------------------------------------------------------------------------


def test_active_ms_adds_the_running_interval() -> None:
    assert active_ms(1500, None, T0) == 1500  # paused
    assert active_ms(1500, T0, T0 + timedelta(seconds=2, milliseconds=250)) == 3750


def test_active_ms_never_goes_backwards_when_the_clock_does() -> None:
    assert active_ms(1500, T0, T0 - timedelta(seconds=5)) == 1500


# --- SessionStateView ---------------------------------------------------------------------------


def _view(**fields: object) -> dict[str, object]:
    values: dict[str, object] = {
        "status": "active",
        "completion_kind": None,
        "current_phase": REQS,
        "phase_turn_count": 2,
        "phase_active_ms": 10_000,
        "active_since": T0,
        "state_version": 7,
        "exit_reasons": {Phase.PROBLEM_INTRODUCTION: "turn_limit"},
        "phases": snapshot().scenario.phases,
        "now": T0 + timedelta(seconds=5, milliseconds=900),
    }
    values.update(fields)
    return build_state_view(**values).model_dump(mode="json")  # type: ignore[arg-type]


def test_view_of_an_active_session() -> None:
    assert _view() == {
        "status": "active",
        "completion_kind": None,
        "current_phase": "requirements_clarification",
        "phases": [
            {"id": "problem_introduction", "state": "done", "exit_reason": "turn_limit"},
            {"id": "requirements_clarification", "state": "current", "exit_reason": None},
            {"id": "capacity_estimation", "state": "pending", "exit_reason": None},
            {"id": "high_level_design", "state": "pending", "exit_reason": None},
            {"id": "deep_dive", "state": "pending", "exit_reason": None},
            {"id": "tradeoffs_wrapup", "state": "pending", "exit_reason": None},
        ],
        "phase_turn_count": 2,
        "phase_turn_limit": 8,
        "soft_target_s": 480,
        "active_elapsed_s": 15,  # 10 s stored + 5.9 s running, floored
        "over_soft_target": False,
        "state_version": 7,
    }


def test_paused_time_is_not_counted() -> None:
    view = _view(status="paused", active_since=None, now=T0 + timedelta(hours=3))
    assert view["active_elapsed_s"] == 10


def test_over_soft_target_only_past_the_target() -> None:
    assert (
        _view(phase_active_ms=480_000, active_since=None, status="paused")["over_soft_target"]
        is False
    )
    over = _view(phase_active_ms=480_000, now=T0 + timedelta(seconds=1))
    assert over["over_soft_target"] is True
    assert over["status"] == "active"  # a soft target never closes anything


def test_view_after_an_early_finish() -> None:
    view = _view(
        status="completed",
        completion_kind="early_finish",
        current_phase=Phase.COMPLETED,
        phase_turn_count=0,
        phase_active_ms=0,
        active_since=None,
        exit_reasons={
            Phase.PROBLEM_INTRODUCTION: "coverage_met",
            Phase.REQUIREMENTS_CLARIFICATION: "early_finish",
        },
    )
    assert [(p["id"], p["state"], p["exit_reason"]) for p in view["phases"]] == [  # type: ignore[attr-defined]
        ("problem_introduction", "done", "coverage_met"),
        ("requirements_clarification", "done", "early_finish"),
        ("capacity_estimation", "pending", None),
        ("high_level_design", "pending", None),
        ("deep_dive", "pending", None),
        ("tradeoffs_wrapup", "pending", None),
    ]
    assert view["phase_turn_limit"] is None
    assert view["soft_target_s"] is None
    assert view["active_elapsed_s"] == 0
    assert view["over_soft_target"] is False


def test_view_after_full_completion() -> None:
    view = _view(
        status="completed",
        completion_kind="full",
        current_phase=Phase.COMPLETED,
        active_since=None,
        exit_reasons=dict.fromkeys(INTERVIEW_PHASE_ORDER, "coverage_met"),
    )
    assert {p["state"] for p in view["phases"]} == {"done"}  # type: ignore[attr-defined]
