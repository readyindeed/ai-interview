"""Explicit smoke scheduling is independent of calibration labels (REA-168)."""

import copy
import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.content.loader import load_catalog
from evals import cli
from evals.dataset import SessionCase, load_cases
from evals.experiment import REPO_ROOT, ComparisonExperiment, load_experiment
from evals.runners.session import next_aligned_turn
from evals.session import least_calls, least_turns, maximum_attempts, maximum_turns


def aligned_data() -> dict[str, Any]:
    source = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
    data = json.loads(source.read_text(encoding="utf-8").splitlines()[0])
    data["schedule"] = "phase_aligned"
    data["fake_report"] = {}
    data["fillers"] = [
        {
            "phase_hint": phase,
            "content": "I cannot provide further detail for this phase.",
            "fake_decision": {
                "json": {
                    **data["turns"][0]["fake_decision"]["json"],
                    "proposed_action": "ask_question",
                    "coverage_updates": [],
                }
            },
        }
        for phase in dict.fromkeys(t["phase_hint"] for t in data["turns"])
    ]
    return data


def test_explicit_alignment_needs_no_calibration_labels() -> None:
    case = SessionCase.model_validate(aligned_data())
    assert case.phase_aligned and case.expected_exits is None and case.report
    assert next_aligned_turn(case, "requirements_clarification", {0})[0] == 1
    # An early requirements exit leaves its other scripted answer unsent.
    assert next_aligned_turn(case, "capacity_estimation", {0, 1})[0] == 3
    # A late requirements exit uses a filler, not the capacity answer.
    index, filler = next_aligned_turn(case, "requirements_clarification", {0, 1, 2})
    assert index is None
    assert filler.phase_hint == "requirements_clarification"
    assert filler.fake_decision.json_answer["coverage_updates"] == []  # type: ignore[index]
    assert filler.fake_requested() == []


@pytest.mark.parametrize("change", ["missing", "duplicate", "advance"])
def test_explicit_alignment_requires_safe_fillers(change: str) -> None:
    data = aligned_data()
    if change == "missing":
        data["fillers"].pop()
    elif change == "duplicate":
        data["fillers"][-1] = copy.deepcopy(data["fillers"][0])
    else:
        data["fillers"][0]["fake_decision"]["json"]["proposed_action"] = "advance_phase"
    with pytest.raises(ValidationError, match="filler"):
        SessionCase.model_validate(data)


def test_aligned_fake_reports_cannot_cite_shifted_message_numbers() -> None:
    data = aligned_data()
    source = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
    data["fake_report"] = json.loads(source.read_text(encoding="utf-8").splitlines()[0])[
        "fake_report"
    ]
    with pytest.raises(ValidationError, match="message aliases"):
        SessionCase.model_validate(data)


def test_smoke_fillers_cannot_fabricate_coverage() -> None:
    data = aligned_data()
    data["fillers"][0]["fake_decision"]["json"]["coverage_updates"] = data["turns"][0][
        "fake_decision"
    ]["json"]["coverage_updates"]
    with pytest.raises(ValidationError, match="evidence-free"):
        SessionCase.model_validate(data)


def test_aligned_smoke_bound_and_paid_details() -> None:
    case = SessionCase.model_validate(aligned_data())
    catalog = load_catalog()
    assert least_turns(case, catalog) == 6
    assert least_calls([case], catalog) == 19
    assert maximum_turns(case, catalog) == 45
    assert maximum_attempts(case, catalog) == 711
    experiment = load_experiment(
        REPO_ROOT / "evals/experiments/m07_session_smoke_baseten_live.yaml"
    )
    assert isinstance(experiment, ComparisonExperiment)
    details = "\n".join(cli.session_details(experiment, [case], catalog))
    assert "at most 45 turns" in details
    assert "711 provider attempts including retries" in details


def test_separate_aligned_case_preserves_original_answers_and_tool_scripts() -> None:
    original = load_cases(REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl", SessionCase)[
        0
    ]
    (case,) = load_cases(
        REPO_ROOT / "evals/datasets/session/smoke_aligned/dev/cases.jsonl", SessionCase
    )
    assert case.phase_aligned and case.expected_exits is None
    assert case.turns == original.turns
    assert case.canvas == original.canvas
    assert case.target_tools == original.target_tools
    assert {f.content for f in case.fillers} == {"I cannot provide further detail for this phase."}
    assert all(not f.fake_requested() for f in case.fillers)
