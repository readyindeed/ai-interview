"""Checklist calibration cases of the session suite (REA-154). Keyless, no database.

A calibration case is a ``SessionCase`` with ``expected_exits``: the exit each
phase should end with (``coverage_met`` for a strong candidate, ``turn_limit``
for a weak one). The runner sends it phase-aligned: a phase's scripted turns
only while the session is in that phase, then the phase's filler turn until the
phase ends. The ``phase_exits_match`` check compares the exits.
"""

import copy
import json
import uuid
from typing import Any

import pytest

from app.content.loader import load_catalog
from app.content.schemas import INTERVIEW_PHASES
from evals import cli
from evals import session as session_suite
from evals.dataset import DatasetError, SessionCase, load_cases
from evals.experiment import (
    EXPERIMENTS_DIR,
    REPO_ROOT,
    ComparisonExperiment,
    load_experiment,
)
from evals.runners.session import (
    PhaseExit,
    ReportRecord,
    SessionRun,
    TurnRecord,
    next_aligned_turn,
)

SMOKE = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
CALIBRATION = REPO_ROOT / "evals/datasets/session/calibration/dev/cases.jsonl"
FAKE = EXPERIMENTS_DIR / "m07_session_calibration.yaml"
LIVE = EXPERIMENTS_DIR / "m07_session_calibration_baseten_live.yaml"
PHASES = list(INTERVIEW_PHASES)
CATALOG = load_catalog()


def _decision(action: str = "ask_question", items: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "json": {
            "intent": "answer",
            "proposed_action": action,
            "coverage_updates": [
                {"item_id": i, "status": "met", "evidence_message_ids": ["$current"]} for i in items
            ],
            "focus_item_id": None,
            "hint_level": 0,
            "assessment_note": "A note.",
            "response_brief": "A brief.",
        }
    }


def _filler(phase: str) -> dict[str, Any]:
    return {"phase_hint": phase, "content": "I am not sure.", "fake_decision": _decision()}


def _strong(**changes: Any) -> dict[str, Any]:
    """The url-shortener smoke case as a strong calibration case."""
    line = next(
        raw
        for raw in SMOKE.read_text(encoding="utf-8").splitlines()
        if json.loads(raw)["id"] == "url-shortener-smoke"
    )
    data: dict[str, Any] = json.loads(line)
    data["id"] = "url-shortener-strong"
    data["turns"][-1]["fake_decision"]["json"]["proposed_action"] = "advance_phase"
    data["expected_exits"] = dict.fromkeys(PHASES, "coverage_met")
    data["fillers"] = [_filler(p) for p in PHASES]
    data["report"] = False
    data["fake_report"] = {}
    data.update(changes)
    return data


def _load(tmp_path: Any, data: dict[str, Any]) -> SessionCase:
    path = tmp_path / "cases.jsonl"
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    (case,) = load_cases(path, SessionCase)
    return case


def _refused(tmp_path: Any, data: dict[str, Any]) -> str:
    with pytest.raises(DatasetError) as caught:
        _load(tmp_path, data)
    return str(caught.value)


# --- The case model ----------------------------------------------------------------------


def test_a_strong_case_is_phase_aligned_and_asks_for_no_report(tmp_path: Any) -> None:
    case = _load(tmp_path, _strong())
    assert case.phase_aligned is True
    assert case.report is False
    assert case.filler_for("deep_dive").content == "I am not sure."


def test_a_smoke_case_is_not_phase_aligned() -> None:
    (case,) = [c for c in load_cases(SMOKE, SessionCase) if c.id == "url-shortener-smoke"]
    assert case.phase_aligned is False
    assert case.report is True


def test_expected_exits_must_name_every_phase(tmp_path: Any) -> None:
    exits = dict.fromkeys(PHASES[:-1], "coverage_met")
    assert "expected_exits must name every phase" in _refused(
        tmp_path, _strong(expected_exits=exits)
    )


def test_a_calibration_case_needs_one_filler_per_phase(tmp_path: Any) -> None:
    fillers = [_filler(p) for p in PHASES[:-1]]
    assert "one filler per phase" in _refused(tmp_path, _strong(fillers=fillers))


def test_fillers_are_for_calibration_cases_only(tmp_path: Any) -> None:
    data = _strong(expected_exits=None)
    data["turns"][-1]["fake_decision"]["json"]["proposed_action"] = "ask_question"
    assert "fillers are for a case with expected_exits" in _refused(tmp_path, data)


def test_a_filler_never_advances(tmp_path: Any) -> None:
    fillers = [_filler(p) for p in PHASES]
    fillers[2]["fake_decision"] = _decision("advance_phase")
    assert "the capacity_estimation filler proposes advance_phase" in _refused(
        tmp_path, _strong(fillers=fillers)
    )


def test_a_coverage_met_phase_ends_on_a_scripted_advance(tmp_path: Any) -> None:
    data = _strong()
    data["turns"][-1]["fake_decision"]["json"]["proposed_action"] = "ask_question"
    assert "tradeoffs_wrapup: the last scripted turn must propose advance_phase" in _refused(
        tmp_path, data
    )


def test_a_coverage_met_phase_advances_only_on_its_last_scripted_turn(tmp_path: Any) -> None:
    data = _strong()
    # Turn 1 and 2 are both requirements turns; turn 2 advances.
    data["turns"][1]["fake_decision"]["json"]["proposed_action"] = "advance_phase"
    assert "requirements_clarification: only the last scripted turn may advance" in _refused(
        tmp_path, data
    )


def test_a_turn_limit_phase_never_advances_in_its_script(tmp_path: Any) -> None:
    exits = {**dict.fromkeys(PHASES, "coverage_met"), "deep_dive": "turn_limit"}
    assert "deep_dive: a turn_limit phase never proposes advance_phase" in _refused(
        tmp_path, _strong(expected_exits=exits)
    )


def test_a_coverage_met_phase_needs_a_scripted_turn(tmp_path: Any) -> None:
    data = _strong()
    data["turns"] = [t for t in data["turns"] if t["phase_hint"] != "tradeoffs_wrapup"]
    data["turns"][-1]["fake_decision"]["json"]["proposed_action"] = "advance_phase"
    assert "tradeoffs_wrapup: a coverage_met phase needs a scripted turn" in _refused(
        tmp_path, data
    )


def test_a_case_without_a_report_has_no_fake_report(tmp_path: Any) -> None:
    raw = json.loads(SMOKE.read_text(encoding="utf-8").splitlines()[0])
    assert "fake_report needs report: true" in _refused(
        tmp_path, _strong(fake_report=raw["fake_report"])
    )


# --- Phase-aligned turn choice -----------------------------------------------------------


def test_the_next_aligned_turn_is_the_first_unsent_scripted_turn_of_the_phase(
    tmp_path: Any,
) -> None:
    case = _load(tmp_path, _strong())
    requirements = [
        i for i, t in enumerate(case.turns) if t.phase_hint == "requirements_clarification"
    ]
    assert next_aligned_turn(case, "requirements_clarification", set()) == (
        requirements[0],
        case.turns[requirements[0]],
    )
    assert next_aligned_turn(case, "requirements_clarification", {requirements[0]}) == (
        requirements[1],
        case.turns[requirements[1]],
    )


def test_the_filler_follows_when_the_phase_has_no_scripted_turn_left(tmp_path: Any) -> None:
    case = _load(tmp_path, _strong())
    sent = {i for i, t in enumerate(case.turns) if t.phase_hint == "problem_introduction"}
    assert next_aligned_turn(case, "problem_introduction", sent) == (
        None,
        case.filler_for("problem_introduction"),
    )


# --- The catalog check -------------------------------------------------------------------


def test_the_catalog_check_refuses_a_coverage_met_script_that_leaves_a_required_item(
    tmp_path: Any,
) -> None:
    data = _strong()
    # The capacity turns mark write-rate, read-rate, storage-growth, key-space.
    for turn in data["turns"]:
        updates = turn["fake_decision"]["json"]["coverage_updates"]
        turn["fake_decision"]["json"]["coverage_updates"] = [
            u for u in updates if u["item_id"] != "read-rate"
        ]
    with pytest.raises(cli.RunRefused, match="capacity_estimation leaves read-rate unmet"):
        cli.check_session_cases([_load(tmp_path, data)], CATALOG)


def test_the_catalog_check_refuses_a_coverage_met_phase_scripted_past_its_turn_limit(
    tmp_path: Any,
) -> None:
    data = _strong()
    intro = data["turns"][0]
    # Problem Introduction allows 3 turns: the 3rd would end on turn_limit.
    extra = copy.deepcopy(intro)
    extra["fake_decision"] = _decision()
    data["turns"] = [extra, copy.deepcopy(extra), intro, *data["turns"][1:]]
    with pytest.raises(cli.RunRefused, match="problem_introduction: 3 scripted turns reach"):
        cli.check_session_cases([_load(tmp_path, data)], CATALOG)


def test_the_catalog_check_names_unknown_filler_items(tmp_path: Any) -> None:
    fillers = [_filler(p) for p in PHASES]
    fillers[0]["fake_decision"] = _decision(items=("no-such-item",))
    with pytest.raises(cli.RunRefused, match="no checklist item no-such-item"):
        cli.check_session_cases([_load(tmp_path, _strong(fillers=fillers))], CATALOG)


# --- Calls, exits and the check ----------------------------------------------------------


def test_least_turns_counts_the_turn_limit_of_a_weak_phase(tmp_path: Any) -> None:
    exits = {**dict.fromkeys(PHASES, "coverage_met"), "deep_dive": "turn_limit"}
    data = _strong(expected_exits=exits)
    for turn in data["turns"]:
        if turn["phase_hint"] == "deep_dive":
            turn["fake_decision"]["json"]["proposed_action"] = "ask_question"
    case = _load(tmp_path, data)
    deep_dive_scripted = sum(1 for t in case.turns if t.phase_hint == "deep_dive")
    # Deep Dive allows 12 turns: a weak phase runs all of them.
    assert session_suite.least_turns(case, CATALOG) == len(case.turns) - deep_dive_scripted + 12
    # No report: two calls per turn only.
    assert session_suite.least_calls([case], CATALOG) == 2 * session_suite.least_turns(
        case, CATALOG
    )


def _run(case: SessionCase, exits: tuple[PhaseExit, ...]) -> SessionRun:
    experiment = load_experiment(FAKE)
    assert isinstance(experiment, ComparisonExperiment)
    turns = tuple(
        TurnRecord(
            index=i,
            phase_hint=t.phase_hint,
            phase_at_start=t.phase_hint,
            phase_after=t.phase_hint,
            outcome="completed",
            output="A reply.",
            turn_ms=50.0,
            first_token_ms=10.0,
            script_index=i,
        )
        for i, t in enumerate(case.turns)
    )
    return SessionRun(
        case=case,
        arm=experiment.arms[0],
        session_id=uuid.uuid4(),
        turns=turns,
        not_sent=(),
        finish="not_needed",
        status="completed",
        completion_kind="normal",
        report=ReportRecord(outcome="not_requested"),
        calls=(),
        traces_by_kind={},
        traces_deleted=0,
        traces_left=0,
        exits=exits,
    )


def _exits(*reasons: str, unmet: tuple[str, ...] = ()) -> tuple[PhaseExit, ...]:
    return tuple(
        PhaseExit(phase=p, exit_reason=r, unmet_item_ids=unmet if r == "turn_limit" else ())
        for p, r in zip(PHASES, reasons, strict=True)
    )


def test_matching_exits_pass_and_an_unrequested_report_is_not_applicable(tmp_path: Any) -> None:
    case = _load(tmp_path, _strong())
    checks = {
        c.name: c for c in session_suite.evaluate_session(_run(case, _exits(*["coverage_met"] * 6)))
    }
    assert checks["phase_exits_match"].status == "pass"
    assert checks["report_completed"].status == "n/a"
    assert checks["finished"].status == "pass"


def test_a_mismatched_exit_fails_and_names_the_phase_and_unmet_items(tmp_path: Any) -> None:
    case = _load(tmp_path, _strong())
    exits = _exits(*["coverage_met"] * 4, "turn_limit", "coverage_met", unmet=("caching",))
    (check,) = [
        c
        for c in session_suite.evaluate_session(_run(case, exits))
        if c.name == "phase_exits_match"
    ]
    assert check.status == "fail"
    assert "deep_dive: expected coverage_met, got turn_limit (unmet: caching)" in check.detail


def test_a_smoke_case_has_no_exit_expectation() -> None:
    (case,) = [c for c in load_cases(SMOKE, SessionCase) if c.id == "url-shortener-smoke"]
    checks = {c.name: c.status for c in session_suite.evaluate_session(_run(case, ()))}
    assert checks["phase_exits_match"] == "n/a"


def test_the_result_records_exits_per_phase_and_counts_matches(tmp_path: Any) -> None:
    case = _load(tmp_path, _strong())
    exits = _exits(*["coverage_met"] * 4, "turn_limit", "coverage_met", unmet=("caching",))
    experiment = load_experiment(FAKE)
    assert isinstance(experiment, ComparisonExperiment)
    from datetime import UTC, datetime

    result = session_suite.build_session_result(
        experiment=experiment,
        adapter="fake",
        catalog=CATALOG,
        cases=[case],
        runs=[_run(case, exits)],
        started_at=datetime(2026, 12, 13, tzinfo=UTC),
        finished_at=datetime(2026, 12, 13, tzinfo=UTC),
    )
    (row,) = result["cases"]
    assert row["exits"][4] == {
        "phase": "deep_dive",
        "expected": "coverage_met",
        "actual": "turn_limit",
        "match": False,
        "unmet_item_ids": ["caching"],
    }
    assert result["arms"]["decision-first"]["phase_exits"] == {"match": 5, "mismatch": 1}


# --- The datasets and experiments --------------------------------------------------------


SCENARIOS = sorted(s.meta.id for s in CATALOG.all())


def test_the_smoke_dataset_has_one_case_per_scenario_following_d13() -> None:
    cases = load_cases(SMOKE, SessionCase)
    assert sorted(c.scenario_id for c in cases) == SCENARIOS
    for case in cases:
        assert len(case.graph().nodes) >= 5, case.id
        assert {(t.tool, t.phase) for t in case.target_tools} == {
            ("estimate_capacity", "capacity_estimation"),
            ("inspect_canvas", "high_level_design"),
            ("add_constraint", "deep_dive"),
        }, case.id
        assert case.report is True and case.expected_exits is None
    cli.check_session_cases(cases, CATALOG)


def test_the_calibration_dataset_has_a_strong_and_a_weak_case_per_scenario() -> None:
    cases = load_cases(CALIBRATION, SessionCase)
    assert sorted(c.id for c in cases) == sorted(
        f"{s}-{kind}" for s in SCENARIOS for kind in ("strong", "weak")
    )
    for case in cases:
        expected = "coverage_met" if case.id.endswith("-strong") else "turn_limit"
        assert case.expected_exits == dict.fromkeys(PHASES, expected), case.id
        assert case.report is False, case.id
    cli.check_session_cases(cases, CATALOG)


@pytest.mark.parametrize("path", [FAKE, LIVE])
def test_the_calibration_experiments_run_the_calibration_dev_set(path: Any) -> None:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.suite == "session"
    assert experiment.dataset_path == CALIBRATION
    assert experiment.mode == ("fake" if path == FAKE else "live")
