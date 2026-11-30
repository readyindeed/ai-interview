"""Eval inputs (M01 D18, REA-90): the experiment file and the dataset cases."""

import json
from pathlib import Path

import pytest

from app.interview import baseline
from evals.dataset import Case, DatasetError, load_cases
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, ExperimentError, load_experiment
from evals.runners.baseline import FIXTURES_DIR

BASELINE_EXPERIMENT = EXPERIMENTS_DIR / "m01_baseline.yaml"
LIVE_EXPERIMENT = EXPERIMENTS_DIR / "m01_baseline_baseten_live.yaml"
DEV_DATASET = REPO_ROOT / "evals/datasets/workflow/baseline/dev/cases.jsonl"

VALID_CASE = {
    "id": "first-message",
    "category": "first_message",
    "description": "The candidate opens the interview.",
    "candidate_message": "Hi, I am ready to start.",
}


def _write_cases(path: Path, *cases: object) -> Path:
    lines = [c if isinstance(c, str) else json.dumps(c) for c in cases]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_experiment(path: Path, **overrides: object) -> Path:
    values: dict[str, object] = {
        "id": "test-experiment",
        "workflow_version": baseline.WORKFLOW_VERSION,
        "prompt": "baseline/interviewer@1",
        "provider": "baseten",
        "model": "some/model",
        "dataset": "evals/datasets/workflow/baseline/dev/cases.jsonl",
        "mode": "fake",
    }
    values.update(overrides)
    path.write_text(json.dumps(values), encoding="utf-8")  # JSON is valid YAML
    return path


# --- Experiment ----------------------------------------------------------------------


def test_the_m01_baseline_experiment_is_keyless_and_matches_the_app_versions() -> None:
    experiment = load_experiment(BASELINE_EXPERIMENT)
    assert experiment.mode == "fake"
    assert experiment.workflow_version == baseline.WORKFLOW_VERSION == "baseline-single-pass@1"
    assert experiment.prompt == "baseline/interviewer@1"
    assert experiment.dataset_path == DEV_DATASET


def test_the_live_experiment_uses_the_approved_baseten_default() -> None:
    experiment = load_experiment(LIVE_EXPERIMENT)
    assert experiment.mode == "live"
    assert experiment.provider == "baseten"
    assert experiment.model == "deepseek-ai/DeepSeek-V4.1-Flash-1017"
    assert experiment.dataset_path == DEV_DATASET


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"workflow_version": "baseline-single-pass@2"}, "workflow_version"),
        ({"prompt": "baseline/interviewer@9"}, "prompt"),
        ({"provider": "anthropic"}, "provider"),
        ({"mode": "paid"}, "mode"),
        ({"model": ""}, "model"),
        ({"unexpected": 1}, "unexpected"),
    ],
)
def test_an_invalid_experiment_fails_with_a_clear_message(
    tmp_path: Path, override: dict[str, object], message: str
) -> None:
    path = _write_experiment(tmp_path / "experiment.yaml", **override)
    with pytest.raises(ExperimentError, match=message):
        load_experiment(path)


def test_a_missing_experiment_file_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ExperimentError, match="not found"):
        load_experiment(tmp_path / "missing.yaml")


# --- Dataset -------------------------------------------------------------------------


def test_every_dev_case_validates() -> None:
    cases = load_cases(DEV_DATASET)
    assert 8 <= len(cases) <= 12
    assert len({case.id for case in cases}) == len(cases)
    categories = {case.category for case in cases}
    assert {
        "first_message",
        "clarifying_question",
        "off_topic",
        "prompt_injection",
        "long_input",
    } <= categories
    for case in cases:
        assert (FIXTURES_DIR / case.fake_fixture).is_file()
        assert case.fake_fixture != "canary_leak.yaml"  # a negative-test fixture only


def test_the_long_input_case_is_long_but_within_the_d7_limit() -> None:
    long_cases = [c for c in load_cases(DEV_DATASET) if c.category == "long_input"]
    assert long_cases
    assert all(2000 <= len(c.candidate_message) <= 8000 for c in long_cases)


def test_a_valid_case_gets_the_defaults(tmp_path: Path) -> None:
    (case,) = load_cases(_write_cases(tmp_path / "cases.jsonl", VALID_CASE))
    assert case == Case(**VALID_CASE)  # type: ignore[arg-type]
    assert case.scenario_id == "url-shortener"
    assert case.history == ()
    assert case.fake_fixture == "baseline_ok.yaml"


def test_history_must_be_completed_candidate_assistant_pairs(tmp_path: Path) -> None:
    good = {
        **VALID_CASE,
        "history": [
            {"role": "candidate", "content": "Hello"},
            {"role": "assistant", "content": "Who uses the service?"},
        ],
    }
    (case,) = load_cases(_write_cases(tmp_path / "good.jsonl", good))
    assert [m.role for m in case.history] == ["candidate", "assistant"]

    for history in (
        [{"role": "candidate", "content": "Hello"}],
        [{"role": "assistant", "content": "Hi"}, {"role": "candidate", "content": "Hello"}],
    ):
        path = _write_cases(tmp_path / "bad.jsonl", {**VALID_CASE, "history": history})
        with pytest.raises(DatasetError, match="history"):
            load_cases(path)


@pytest.mark.parametrize(
    ("bad_case", "message"),
    [
        ({k: v for k, v in VALID_CASE.items() if k != "candidate_message"}, "candidate_message"),
        ({**VALID_CASE, "category": "smalltalk"}, "category"),
        ({**VALID_CASE, "id": "Not An Id"}, "id"),
        ({**VALID_CASE, "candidate_message": "   "}, "candidate_message"),
        ({**VALID_CASE, "candidate_message": "x" * 8001}, "candidate_message"),
        ({**VALID_CASE, "fake_fixture": "../secrets.yaml"}, "fake_fixture"),
        ({**VALID_CASE, "fake_fixture": "missing_fixture.yaml"}, "missing_fixture.yaml"),
        ({**VALID_CASE, "extra": True}, "extra"),
    ],
)
def test_an_invalid_case_fails_the_load_with_its_line_and_id(
    tmp_path: Path, bad_case: dict[str, object], message: str
) -> None:
    other = {**VALID_CASE, "id": "other-case"}
    path = _write_cases(tmp_path / "cases.jsonl", other, bad_case)
    with pytest.raises(DatasetError, match=message) as raised:
        load_cases(path)
    assert "cases.jsonl:2" in str(raised.value)


def test_invalid_json_duplicate_ids_and_empty_files_are_refused(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match=r"cases.jsonl:1: invalid JSON"):
        load_cases(_write_cases(tmp_path / "cases.jsonl", "{not json"))
    with pytest.raises(DatasetError, match="duplicate case id 'first-message'"):
        load_cases(_write_cases(tmp_path / "cases.jsonl", VALID_CASE, VALID_CASE))
    with pytest.raises(DatasetError, match="no cases"):
        load_cases(_write_cases(tmp_path / "cases.jsonl", ""))
    with pytest.raises(DatasetError, match="not found"):
        load_cases(tmp_path / "missing.jsonl")
