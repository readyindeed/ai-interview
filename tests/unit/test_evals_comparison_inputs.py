"""Comparison experiments (M02 D15, REA-45): several arms over the same decision cases.

Nothing here reaches a database or a provider.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.interview import baseline
from app.interview.workflow.runner import WORKFLOW_VERSION as DECISION_FIRST
from evals.dataset import DecisionCase, load_cases
from evals.experiment import (
    DECISION_FIRST_PROMPT,
    EXPERIMENTS_DIR,
    REPO_ROOT,
    ComparisonExperiment,
    Experiment,
    ExperimentError,
    load_experiment,
)

DECISION_DEV = REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl"
COMPARISON = EXPERIMENTS_DIR / "m02_single_vs_decision_first.yaml"
COMPARISON_LIVE = EXPERIMENTS_DIR / "m02_single_vs_decision_first_baseten_live.yaml"
REASONING_LIVE = EXPERIMENTS_DIR / "m02_baseten_reasoning_effort_live.yaml"
OPENAI_SMOKE = EXPERIMENTS_DIR / "m02_openai_decision_schema_smoke_live.yaml"

SINGLE = {
    "id": "single-pass",
    "workflow_version": "baseline-single-pass@1",
    "prompt": "baseline_response@1",
}
DECIDE = {
    "id": "decision-first",
    "workflow_version": "decision-first@5",
    "prompt": DECISION_FIRST_PROMPT,
}


def _comparison(experiment: Any) -> ComparisonExperiment:
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


def _write(path: Path, **overrides: Any) -> Path:
    values: dict[str, Any] = {
        "id": "test-comparison",
        "provider": "baseten",
        "model": "some/model",
        "dataset": "evals/datasets/component/decision/dev/cases.jsonl",
        "mode": "fake",
        "arms": [SINGLE, DECIDE],
    }
    values.update(overrides)
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


def test_the_decision_first_prompt_names_both_task_versions() -> None:
    """M03 A2: the manifest's task versions; ``lock.json`` pins the files."""
    assert DECISION_FIRST_PROMPT == "decision@6+response@5"


@pytest.mark.parametrize("path", sorted(EXPERIMENTS_DIR.glob("*.yaml")), ids=lambda p: p.name)
def test_every_experiment_file_loads_with_the_current_versions(path: Path) -> None:
    """REA-18: the M01 and M02 experiments follow the new prompt version format."""
    load_experiment(path)


def test_the_m02_comparison_is_keyless_and_runs_both_workflows_on_the_dev_cases() -> None:
    experiment = _comparison(load_experiment(COMPARISON))
    assert experiment.mode == "fake"
    assert experiment.dataset_path == DECISION_DEV
    assert [(a.id, a.workflow_version, a.prompt, a.component) for a in experiment.arms] == [
        ("single-pass", baseline.WORKFLOW_VERSION, "baseline_response@1", None),
        ("decision-first", DECISION_FIRST, DECISION_FIRST_PROMPT, None),
    ]
    assert experiment.cases is None


def test_the_live_comparison_is_the_same_run_on_the_approved_baseten_default() -> None:
    fake = _comparison(load_experiment(COMPARISON))
    live = _comparison(load_experiment(COMPARISON_LIVE))
    assert live.mode == "live"
    assert live.provider == fake.provider == "baseten"
    assert live.model == fake.model == Settings.model_fields["baseten_model"].default
    assert live.dataset == fake.dataset
    assert live.arms == fake.arms


def test_the_reasoning_experiment_varies_only_reasoning_effort_per_task() -> None:
    experiment = _comparison(load_experiment(REASONING_LIVE))
    assert experiment.mode == "live"
    assert experiment.provider == "baseten"
    assert [(a.component, a.reasoning_effort) for a in experiment.arms] == [
        ("decision", "runtime"),
        ("decision", "none"),
        ("response", "runtime"),
        ("response", "none"),
    ]
    assert {a.workflow_version for a in experiment.arms} == {DECISION_FIRST}
    assert {a.prompt for a in experiment.arms} == {DECISION_FIRST_PROMPT}


def test_the_openai_smoke_is_one_real_decision_call() -> None:
    experiment = _comparison(load_experiment(OPENAI_SMOKE))
    assert experiment.mode == "live"
    assert experiment.provider == "openai"
    assert experiment.model == Settings.model_fields["openai_model"].default
    (arm,) = experiment.arms
    assert arm.component == "decision"
    assert arm.reasoning_effort == "runtime"
    assert experiment.cases is not None and len(experiment.cases) == 1
    known = {c.id: c for c in load_cases(experiment.dataset_path, DecisionCase)}
    (case_id,) = experiment.cases
    # A case with coverage updates and evidence: the schema's lists are exercised.
    fake = known[case_id].fake_decision.json_answer
    assert fake is not None and fake["coverage_updates"]


def test_the_m01_experiment_still_loads_as_a_single_workflow_run() -> None:
    assert isinstance(load_experiment(EXPERIMENTS_DIR / "m01_baseline.yaml"), Experiment)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"arms": []}, "arms"),
        ({"arms": [SINGLE, {**DECIDE, "id": "single-pass"}]}, "unique"),
        ({"arms": [{**DECIDE, "workflow_version": "decision-first@9"}]}, "decision-first@9"),
        ({"arms": [{**DECIDE, "prompt": "decision@1"}]}, "decision@1"),
        ({"arms": [{**SINGLE, "prompt": DECISION_FIRST_PROMPT}]}, "baseline_response@1"),
        ({"arms": [{**SINGLE, "component": "decision"}]}, "component"),
        ({"arms": [{**DECIDE, "component": "judge"}]}, "component"),
        ({"arms": [{**DECIDE, "reasoning_effort": "high"}]}, "reasoning_effort"),
        (
            {"provider": "openai", "arms": [{**DECIDE, "reasoning_effort": "none"}]},
            "baseten",
        ),
        ({"cases": []}, "cases"),
        ({"workflow_version": "decision-first@5"}, "workflow_version"),
        # REA-45: the guard changed in @2, so a file still naming @1 is refused.
        ({"arms": [{**DECIDE, "workflow_version": "decision-first@1"}]}, "decision-first@1"),
        # REA-119: pacing is a fixed wait between live runs, 0 to 60 seconds.
        # REA-126 (A18): the full-history baseline is a decision-only arm.
        ({"arms": [{**DECIDE, "context": "summaries"}]}, "context"),
        ({"arms": [{**DECIDE, "context": "full_history"}]}, "component: decision"),
        (
            {"arms": [{**DECIDE, "component": "response", "context": "full_history"}]},
            "component: decision",
        ),
        ({"arms": [{**SINGLE, "context": "full_history"}]}, "component"),
        ({"mode": "live", "pace_seconds": -1}, "pace_seconds"),
        ({"mode": "live", "pace_seconds": 61}, "pace_seconds"),
        ({"pace_seconds": 5}, "live"),
    ],
)
def test_an_invalid_comparison_is_refused_with_a_clear_message(
    tmp_path: Path, overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(ExperimentError, match=message):
        load_experiment(_write(tmp_path / "experiment.yaml", **overrides))


# --- Context strategy (REA-126, A18) ---------------------------------------------------


def test_an_arm_uses_the_phase_summaries_unless_it_names_the_full_history() -> None:
    for arm in _comparison(load_experiment(COMPARISON)).arms:
        assert arm.context == "phase_summaries"


def test_a_decision_only_arm_may_use_the_full_history(tmp_path: Path) -> None:
    arms = [
        {**DECIDE, "id": "phase-summaries", "component": "decision"},
        {**DECIDE, "id": "full-history", "component": "decision", "context": "full_history"},
    ]
    experiment = _comparison(load_experiment(_write(tmp_path / "experiment.yaml", arms=arms)))
    assert [arm.context for arm in experiment.arms] == ["phase_summaries", "full_history"]


# --- Pacing (REA-119) -------------------------------------------------------------------


def test_pacing_is_off_unless_the_experiment_sets_it() -> None:
    assert _comparison(load_experiment(COMPARISON)).pace_seconds == 0
    assert _comparison(load_experiment(OPENAI_SMOKE)).pace_seconds == 0


def test_a_live_comparison_may_set_a_pace(tmp_path: Path) -> None:
    path = _write(tmp_path / "experiment.yaml", mode="live", pace_seconds=8)
    assert _comparison(load_experiment(path)).pace_seconds == 8


@pytest.mark.parametrize("path", [COMPARISON_LIVE, REASONING_LIVE])
def test_the_baseten_live_runs_are_paced(path: Path) -> None:
    # Baseten's unverified tier allows 15 requests a minute; a decision-first
    # run makes two calls, so 8 s between runs keeps under it.
    assert _comparison(load_experiment(path)).pace_seconds == 8
