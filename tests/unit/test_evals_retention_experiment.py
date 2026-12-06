"""The retention experiment files and the ``suite`` field (M03 D15, A18; REA-57)."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from evals.experiment import (
    DECISION_FIRST_PROMPT,
    EXPERIMENTS_DIR,
    ComparisonExperiment,
    ExperimentError,
    load_experiment,
)

RETENTION_DEV = "evals/datasets/workflow/context_retention/dev/cases.jsonl"
RETENTION_HELDOUT = "evals/datasets/workflow/context_retention/heldout/cases.jsonl"
DECISION_DEV = "evals/datasets/component/decision/dev/cases.jsonl"
FAKE = EXPERIMENTS_DIR / "m03_context_retention.yaml"
LIVE = EXPERIMENTS_DIR / "m03_context_retention_baseten_live.yaml"


def _arm(arm_id: str, context: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": arm_id,
        "workflow_version": "decision-first@3",
        "prompt": DECISION_FIRST_PROMPT,
        "component": "decision",
        "context": context,
        **extra,
    }


def _retention(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "retention",
        "suite": "context_retention",
        "provider": "baseten",
        "model": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        "dataset": RETENTION_DEV,
        "mode": "fake",
        "arms": [_arm("full-history", "full_history"), _arm("phase-summaries", "phase_summaries")],
    }
    data.update(changes)
    return data


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "experiment.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_a_comparison_is_a_decision_suite_by_default() -> None:
    experiment = load_experiment(EXPERIMENTS_DIR / "m02_single_vs_decision_first.yaml")
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.suite == "decision"


def test_the_keyless_retention_experiment_compares_the_two_contexts_fairly() -> None:
    experiment = load_experiment(FAKE)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.suite == "context_retention"
    assert experiment.mode == "fake"
    assert experiment.dataset == RETENTION_DEV
    assert [arm.context for arm in experiment.arms] == ["full_history", "phase_summaries"]
    # A11/A18: the arms differ in the context only.
    for field in ("workflow_version", "prompt", "component", "reasoning_effort"):
        assert len({getattr(arm, field) for arm in experiment.arms}) == 1, field
    assert experiment.judge is not None


def test_the_live_retention_experiment_is_paced_on_the_dev_cases() -> None:
    experiment = load_experiment(LIVE)
    fake = load_experiment(FAKE)
    assert isinstance(experiment, ComparisonExperiment)
    assert isinstance(fake, ComparisonExperiment)
    assert experiment.mode == "live"
    assert experiment.pace_seconds == 8
    assert experiment.dataset == RETENTION_DEV
    assert (experiment.provider, experiment.model) == (fake.provider, fake.model)
    assert experiment.arms == fake.arms


@pytest.mark.parametrize("path", [FAKE, LIVE], ids=["fake", "live"])
def test_the_retention_judge_output_limit_fits_one_verdict_per_fact(path: Path) -> None:
    """The first live run (2026-12-06) cut a 7-fact answer at 1024 tokens
    (``decision_truncated``); seven verdicts with 300-character rationales need more."""
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.judge is not None
    assert experiment.judge.max_output_tokens == 2048


def test_a_retention_suite_runs_decision_arms_only(tmp_path: Path) -> None:
    whole_turn = {k: v for k, v in _arm("whole", "phase_summaries").items() if k != "component"}
    with pytest.raises(ExperimentError, match="component: decision"):
        load_experiment(_write(tmp_path, _retention(arms=[whole_turn])))


def test_the_judge_is_allowed_on_the_retention_dev_cases_only(tmp_path: Path) -> None:
    judge = {"provider": "baseten", "model": "zai-org/GLM-5.3-Flash", "max_calls": 10}
    loaded = load_experiment(_write(tmp_path, _retention(judge=judge)))
    assert isinstance(loaded, ComparisonExperiment)
    for dataset in (RETENTION_HELDOUT, DECISION_DEV):
        with pytest.raises(ExperimentError, match="judge"):
            load_experiment(_write(tmp_path, _retention(judge=judge, dataset=dataset)))
