"""The report eval experiments (M06 D16, A15; REA-79).

Two comparisons. ``m06_report_single_vs_parallel`` runs the ``report`` suite
(whole report jobs) with arms that differ in ``strategy`` only;
``m06_report_anchored_vs_unanchored`` runs the ``report_criterion`` suite (one
criterion call per case) with arms that differ in ``rubric_anchors`` only. Both
fields are eval-only: the app's jobs always run ``parallel`` with anchors.
"""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.reports.prompts import report_prompt_versions
from app.reports.service import WORKFLOW_VERSION
from evals.experiment import (
    DECISION_FIRST_PROMPT,
    EXPERIMENTS_DIR,
    JUDGE_DATASETS,
    REPO_ROOT,
    REPORT_PROMPT,
    WORKFLOW_PROMPTS,
    Arm,
    ComparisonExperiment,
    load_experiment,
)

REPORT_DEV = "evals/datasets/workflow/report/dev/cases.jsonl"
CRITERION_DEV = "evals/datasets/component/report_criterion/dev/cases.jsonl"
SINGLE_VS_PARALLEL = (
    "m06_report_single_vs_parallel.yaml",
    "m06_report_single_vs_parallel_baseten_live.yaml",
)
ANCHORED = (
    "m06_report_anchored_vs_unanchored.yaml",
    "m06_report_anchored_vs_unanchored_baseten_live.yaml",
)
# REA-145: one report job per strategy, to see whether the provider accepts the calls.
SMOKE = (
    "m06_report_provider_smoke.yaml",
    "m06_report_provider_smoke_baseten_live.yaml",
)


def _arm(**fields: Any) -> Arm:
    return Arm.model_validate(
        {"id": "a", "workflow_version": WORKFLOW_VERSION, "prompt": REPORT_PROMPT, **fields}
    )


def _experiment(
    suite: str, dataset: str, *arms: dict[str, Any], **fields: Any
) -> ComparisonExperiment:
    return ComparisonExperiment.model_validate(
        {
            "id": "x",
            "suite": suite,
            "provider": "baseten",
            "model": "m",
            "dataset": dataset,
            "mode": "fake",
            "arms": [
                {"workflow_version": WORKFLOW_VERSION, "prompt": REPORT_PROMPT, **arm}
                for arm in arms
            ],
            **fields,
        }
    )


def test_the_report_workflow_runs_the_three_report_prompts() -> None:
    versions = report_prompt_versions()
    assert (
        "+".join(
            versions[task]
            for task in ("report_criterion_eval", "report_single_pass_eval", "report_synthesis")
        )
        == REPORT_PROMPT
    )
    assert WORKFLOW_PROMPTS[WORKFLOW_VERSION] == REPORT_PROMPT


def test_a_report_arm_defaults_to_the_runtime_configuration() -> None:
    arm = _arm()
    assert (arm.strategy, arm.rubric_anchors) == ("parallel", "included")


def test_a_report_arm_is_never_a_component_of_decision_first() -> None:
    with pytest.raises(ValidationError, match="component arm"):
        _arm(component="decision")


@pytest.mark.parametrize("field", [{"strategy": "single_pass"}, {"rubric_anchors": "omitted"}])
def test_strategy_and_anchors_belong_to_report_arms_only(field: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="report arm"):
        Arm.model_validate(
            {
                "id": "a",
                "workflow_version": "decision-first@6",
                "prompt": DECISION_FIRST_PROMPT,
                "component": "decision",
                **field,
            }
        )


def test_the_unanchored_prompt_is_for_the_parallel_criterion_call_only() -> None:
    with pytest.raises(ValidationError, match="rubric_anchors omitted"):
        _arm(strategy="single_pass", rubric_anchors="omitted")


def test_a_report_suite_runs_report_arms_only() -> None:
    with pytest.raises(ValidationError, match="report arms only"):
        ComparisonExperiment.model_validate(
            {
                "id": "x",
                "suite": "report",
                "provider": "baseten",
                "model": "m",
                "dataset": REPORT_DEV,
                "mode": "fake",
                "arms": [
                    {
                        "id": "d",
                        "workflow_version": "decision-first@6",
                        "prompt": DECISION_FIRST_PROMPT,
                        "component": "decision",
                    }
                ],
            }
        )


def test_another_suite_runs_no_report_arm() -> None:
    with pytest.raises(ValidationError, match="report suite"):
        _experiment("decision", "evals/datasets/component/decision/dev/cases.jsonl", {"id": "r"})


def test_a_criterion_case_has_no_single_pass() -> None:
    with pytest.raises(ValidationError, match="single_pass"):
        _experiment("report_criterion", CRITERION_DEV, {"id": "s", "strategy": "single_pass"})


def test_both_report_suites_may_be_judged_on_their_dev_cases_only() -> None:
    assert JUDGE_DATASETS["report"] == REPO_ROOT / REPORT_DEV
    assert JUDGE_DATASETS["report_criterion"] == REPO_ROOT / CRITERION_DEV
    judge = {"provider": "baseten", "model": "zai-org/GLM-5.3-Flash", "max_calls": 1}
    with pytest.raises(ValidationError, match="curated report dev dataset"):
        _experiment(
            "report",
            "evals/datasets/workflow/report/heldout/cases.jsonl",
            {"id": "p"},
            judge=judge,
        )


def _arms(path: Path) -> list[dict[str, Any]]:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    return [arm.model_dump(exclude={"id"}) for arm in experiment.arms]


@pytest.mark.parametrize("name", [*SINGLE_VS_PARALLEL, *ANCHORED, *SMOKE])
def test_the_committed_experiments_load(name: str) -> None:
    experiment = load_experiment(EXPERIMENTS_DIR / name)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.mode == ("live" if name.endswith("_live.yaml") else "fake")
    assert "heldout" not in str(experiment.dataset_path)


@pytest.mark.parametrize("name", [*SINGLE_VS_PARALLEL, *SMOKE])
def test_single_vs_parallel_differs_in_the_strategy_only(name: str) -> None:
    experiment = load_experiment(EXPERIMENTS_DIR / name)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.suite == "report"
    first, second = _arms(EXPERIMENTS_DIR / name)
    assert {first.pop("strategy"), second.pop("strategy")} == {"parallel", "single_pass"}
    assert first == second


@pytest.mark.parametrize("name", ANCHORED)
def test_anchored_vs_unanchored_differs_in_the_anchors_only(name: str) -> None:
    experiment = load_experiment(EXPERIMENTS_DIR / name)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.suite == "report_criterion"
    first, second = _arms(EXPERIMENTS_DIR / name)
    assert {first.pop("rubric_anchors"), second.pop("rubric_anchors")} == {"included", "omitted"}
    assert first == second


@pytest.mark.parametrize(("fake", "live"), [SINGLE_VS_PARALLEL, ANCHORED, SMOKE])
def test_a_live_variant_matches_its_fake_experiment(fake: str, live: str) -> None:
    keyless = load_experiment(EXPERIMENTS_DIR / fake)
    paid = load_experiment(EXPERIMENTS_DIR / live)
    assert isinstance(keyless, ComparisonExperiment)
    assert isinstance(paid, ComparisonExperiment)
    assert (paid.suite, paid.dataset, paid.arms, paid.provider, paid.model) == (
        keyless.suite,
        keyless.dataset,
        keyless.arms,
        keyless.provider,
        keyless.model,
    )


def test_the_smoke_runs_one_case_with_no_judge() -> None:
    keyless, paid = (load_experiment(EXPERIMENTS_DIR / name) for name in SMOKE)
    assert isinstance(keyless, ComparisonExperiment)
    assert isinstance(paid, ComparisonExperiment)
    assert keyless.cases == paid.cases == ("strong-full-interview",)
    assert keyless.judge is None and paid.judge is None


def test_call_pacing_is_for_live_runs() -> None:
    with pytest.raises(ValidationError, match="call_pace_seconds is for live runs"):
        _experiment("report", REPORT_DEV, {"id": "p"}, call_pace_seconds=4)


def test_call_pacing_is_for_the_report_and_session_suites_only() -> None:
    # REA-149: a session's report job paces its criterion calls too.
    with pytest.raises(ValidationError, match="call_pace_seconds is for the report and session"):
        _experiment(
            "report_criterion", CRITERION_DEV, {"id": "p"}, mode="live", call_pace_seconds=4
        )


def test_a_live_report_run_may_pace_its_calls() -> None:
    experiment = _experiment("report", REPORT_DEV, {"id": "p"}, mode="live", call_pace_seconds=4)
    assert experiment.call_pace_seconds == 4
    assert _experiment("report", REPORT_DEV, {"id": "p"}).call_pace_seconds == 0


@pytest.mark.parametrize("name", ["m06_report_single_vs_parallel_baseten_live.yaml", SMOKE[1]])
def test_live_report_runs_pace_their_calls_to_baseten_s_tier(name: str) -> None:
    # 15 requests a minute: one call start every 4 s (REA-145).
    experiment = load_experiment(EXPERIMENTS_DIR / name)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.call_pace_seconds == 4
