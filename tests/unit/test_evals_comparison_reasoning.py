"""REA-121: result provenance distinguishes runtime settings per task and arm."""

from datetime import UTC, datetime

import pytest

from app.content.loader import load_catalog
from evals.comparison import build_comparison_result
from evals.experiment import EXPERIMENTS_DIR, ComparisonExperiment, load_experiment


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        (
            "m02_single_vs_decision_first_baseten_live.yaml",
            {
                "single-pass": {"baseline_response": "none"},
                "decision-first": {"decision": "provider_default", "response": "provider_default"},
            },
        ),
        (
            "m02_baseten_reasoning_effort_live.yaml",
            {
                "decision-runtime": {"decision": "provider_default"},
                "decision-none": {"decision": "none"},
                "response-runtime": {"response": "provider_default"},
                "response-none": {"response": "none"},
            },
        ),
        (
            "m02_openai_decision_schema_smoke_live.yaml",
            {"decision-schema": {"decision": "provider_default"}},
        ),
        (
            "m02_single_vs_decision_first.yaml",
            {
                "single-pass": {"baseline_response": "not_applicable"},
                "decision-first": {"decision": "not_applicable", "response": "not_applicable"},
            },
        ),
    ],
)
def test_result_records_effective_reasoning_even_before_any_call(
    filename: str, expected: dict[str, dict[str, str]]
) -> None:
    experiment = load_experiment(EXPERIMENTS_DIR / filename)
    assert isinstance(experiment, ComparisonExperiment)
    now = datetime.now(UTC)
    # No runs: failed/aborted and skipped arms still need their configuration.
    result = build_comparison_result(
        experiment=experiment,
        adapter="fake" if experiment.mode == "fake" else "litellm",
        catalog=load_catalog(),
        cases=[],
        runs=[],
        started_at=now,
        finished_at=now,
    )
    versions = result["versions"]["arms"]
    assert {key: value["effective_reasoning_effort"] for key, value in versions.items()} == expected
    # Keep the requested setting too: "runtime" is a policy selector, not an effort.
    assert {key: value["reasoning_effort"] for key, value in versions.items()} == {
        arm.id: arm.reasoning_effort for arm in experiment.arms
    }
