"""The eval CLI with the canvas grounding experiment (M04 D16; REA-94).

Nothing here reaches a database or a provider: the run itself is replaced, or
the result is built from runs made in memory.
"""

import io
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.content.loader import load_catalog
from evals import cli, grounding
from evals.dataset import CanvasGroundingCase, load_cases
from evals.experiment import (
    EXPERIMENTS_DIR,
    REPO_ROOT,
    ComparisonExperiment,
    ExperimentError,
    load_experiment,
)
from evals.runners.grounding import GroundingRun

FAKE = EXPERIMENTS_DIR / "m04_canvas_grounding.yaml"
LIVE = EXPERIMENTS_DIR / "m04_canvas_grounding_baseten_live.yaml"
DEV = REPO_ROOT / "evals/datasets/component/canvas_grounding/dev/cases.jsonl"
HELDOUT = REPO_ROOT / "evals/datasets/component/canvas_grounding/heldout/cases.jsonl"


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replaces every run: nothing opens the database or calls a model."""
    calls: list[dict[str, Any]] = []

    def fake_execute(*args: object, **kwargs: object) -> int:
        calls.append({"args": args, "kwargs": kwargs})
        return 0

    for name in ("execute", "execute_comparison", "execute_retention", "execute_grounding"):
        monkeypatch.setattr(cli, name, fake_execute)
    return calls


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def _experiment(path: Path = FAKE) -> ComparisonExperiment:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


def _cases() -> list[CanvasGroundingCase]:
    return load_cases(DEV, CanvasGroundingCase)


def _yaml(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


# --- The experiment files -------------------------------------------------------------------


def test_the_keyless_experiment_is_one_decision_arm_over_the_dev_cases() -> None:
    experiment = _experiment()
    assert (experiment.suite, experiment.mode) == ("canvas_grounding", "fake")
    assert experiment.dataset_path.resolve() == DEV.resolve()
    (arm,) = experiment.arms
    assert (arm.component, arm.context) == ("decision", "phase_summaries")
    assert experiment.judge is not None
    # REA-130: room for reasoning tokens in the judge's answer.
    assert experiment.judge.max_output_tokens == 2048
    assert experiment.judge.max_calls == len(_cases())


def test_the_live_file_differs_from_the_keyless_one_only_in_mode_and_pacing() -> None:
    fake, live = _yaml(FAKE), _yaml(LIVE)
    assert live["mode"] == "live"
    assert live["pace_seconds"] > 0
    for key in ("suite", "provider", "model", "dataset", "arms", "judge"):
        assert live[key] == fake[key], key
    assert "heldout" not in live["dataset"]


@pytest.mark.parametrize(
    "change",
    [
        {"arms": [{"id": "whole", "workflow_version": "decision-first@3"}]},
        {"dataset": str(HELDOUT.relative_to(REPO_ROOT))},
    ],
    ids=["whole-turn-arm", "judge-on-heldout"],
)
def test_the_grounding_suite_refuses_other_arms_and_a_judged_heldout_set(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    data = _yaml(FAKE)
    if "arms" in change:
        change["arms"][0]["prompt"] = data["arms"][0]["prompt"]
    data.update(change)
    path = tmp_path / "experiment.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ExperimentError):
        load_experiment(path)


# --- The CLI ------------------------------------------------------------------------------


@pytest.mark.usefixtures("live_env")
def test_the_keyless_run_goes_to_the_grounding_runner(executed: list[dict[str, Any]]) -> None:
    code, _, err = _main("run", str(FAKE))
    assert code == 0, err
    (call,) = executed
    experiment, cases = call["args"][:2]
    assert experiment.suite == "canvas_grounding"
    assert [c.id for c in cases] == [c.id for c in _cases()]
    assert all(isinstance(c, CanvasGroundingCase) for c in cases)
    assert "judge_name" not in call["kwargs"]


@pytest.mark.usefixtures("live_env")
def test_the_grounding_judge_is_opt_in_by_its_own_name(executed: list[dict[str, Any]]) -> None:
    code, _, err = _main("run", str(FAKE), "--judge", "canvas_grounding@3")
    assert code == 0, err
    assert executed[0]["kwargs"]["judge_name"] == "canvas_grounding@3"


@pytest.mark.usefixtures("live_env")
def test_the_released_v2_judge_is_no_longer_run(executed: list[dict[str, Any]]) -> None:
    # REA-136: each suite runs one judge; v3 replaces v2, whose file stays as released.
    code, _, err = _main("run", str(FAKE), "--judge", "canvas_grounding@2")
    assert code == 2
    assert "canvas_grounding@3" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize(
    ("experiment", "judge"),
    [
        (FAKE, "response_quality@1"),
        (FAKE, "context_retention@1"),
        (EXPERIMENTS_DIR / "m03_context_retention.yaml", "canvas_grounding@3"),
    ],
    ids=["grounding-with-response-judge", "grounding-with-retention-judge", "retention-with-ours"],
)
def test_a_judge_of_another_suite_is_refused(
    executed: list[dict[str, Any]], experiment: Path, judge: str
) -> None:
    code, _, err = _main("run", str(experiment), "--judge", judge)
    assert code == 2
    assert "judge" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_live_run_without_allow_paid_is_refused(executed: list[dict[str, Any]]) -> None:
    code, _, err = _main("run", str(LIVE))
    assert code == 2
    assert "--allow-paid" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_live_run_shows_its_calls_judge_and_pacing_before_the_yes(
    executed: list[dict[str, Any]],
) -> None:
    code, out, err = _main(
        "run", str(LIVE), "--allow-paid", "--judge", "canvas_grounding@3", stdin=_Tty("no\n")
    )
    assert code == 2
    assert executed == []
    count = len(_cases())
    assert "PAID" in out
    assert f"cases: {count}" in out
    assert f"calls: at least {count} decision" in out
    assert "pacing: 8 s between runs" in out
    assert "judge: canvas_grounding@3, baseten/zai-org/GLM-5.3-Flash" in out
    assert f"at most {count} logical calls" in out
    assert "judge output limit: 2048 tokens" in out
    assert "not confirmed" in err


@pytest.mark.usefixtures("live_env")
def test_the_judge_budget_must_cover_every_run(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    count = len(_cases())
    text = FAKE.read_text(encoding="utf-8").replace(f"max_calls: {count}", "max_calls: 3")
    path = tmp_path / "fake.yaml"
    path.write_text(text, encoding="utf-8")
    code, _, err = _main("run", str(path), "--judge", "canvas_grounding@3")
    assert code == 2
    assert "judge call budget 3" in err
    assert executed == []


def test_an_unknown_scenario_is_refused_before_anything_runs(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    line = json.loads(DEV.read_text(encoding="utf-8").splitlines()[0])
    line["scenario_id"] = "no-such-scenario"
    dataset = tmp_path / "cases.jsonl"
    dataset.write_text(json.dumps(line) + "\n", encoding="utf-8")
    data = _yaml(FAKE)
    data.pop("judge")
    data["dataset"] = str(dataset)
    path = tmp_path / "experiment.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    code, _, err = _main("run", str(path))
    assert code == 2
    assert "no-such-scenario" in err
    assert executed == []


# --- The result ---------------------------------------------------------------------------


def test_the_result_names_the_suite_versions_and_is_marked_as_wiring_only() -> None:
    experiment = _experiment()
    cases = _cases()[:1]
    run = GroundingRun(
        case=cases[0],
        arm=experiment.arms[0],
        session_id=uuid.uuid4(),
        outcome="error:decision_invalid",
        calls=(),
    )
    now = datetime.now(UTC)
    result = grounding.build_grounding_result(
        experiment=experiment,
        adapter="fake",
        catalog=load_catalog(),
        cases=cases,
        runs=[run],
        started_at=now,
        finished_at=now,
    )
    assert result["kind"] == "canvas_grounding"
    assert "wiring" in result["note"]
    versions = result["versions"]
    assert versions["projection_version"] == 1
    assert versions["arms"]["decision"]["effective_reasoning_effort"] == {
        "decision": "not_applicable"
    }
    assert versions["dataset"]["case_count"] == 1
    assert set(versions["scenarios"]) == {"url-shortener"}
    (case,) = result["cases"]
    assert (case["id"], case["family"], case["passed"]) == (cases[0].id, cases[0].family, False)
    assert case["checks"][0]["name"] == "decision_completed"
    assert grounding.failed_runs(result) == 1


DEV_LIVE_RUN = "20261209T084134284513Z-m04-canvas-grounding-baseten-live"
HELDOUT_LIVE_RUN = "20261209T084553120367Z-m04-canvas-grounding-heldout-baseten-live"


def test_the_summary_records_the_configuration_and_the_approved_live_runs() -> None:
    """REA-133: one approved dev run and one approved held-out run. A measured row
    names its run; a judge row says it is uncalibrated; the rest stay pending."""
    text = (REPO_ROOT / "docs/development/experiments/M04-canvas-grounding.md").read_text(
        encoding="utf-8"
    )
    experiment = _experiment()
    assert experiment.judge is not None
    for item in (
        experiment.model,
        experiment.judge.model,
        "decision@4+response@4",
        "canvas_grounding@2",
        "canvas_grounding@3",
        "m04_canvas_grounding_baseten_live.yaml",
        DEV_LIVE_RUN,
        HELDOUT_LIVE_RUN,
    ):
        assert item in text, item
    results = text.split("## Results", 1)[1].split("\n## ", 1)[0]
    table = results.split("| Measure |", 1)[1].split("\n\n", 1)[0]
    rows = [line for line in table.splitlines() if line.startswith("| ")]
    measures = [row for row in rows if not set(row) <= {"|", "-", " "}]
    assert len(measures) >= 8
    for row in measures:
        assert "pending" in row or "dev run" in row or "held-out run" in row, row
        if "design_relevance" in row or "alternative_accepted" in row:
            assert "uncalibrated" in row, row
    for measure in ("quality", "latency", "token", "cost"):
        assert measure in results.lower(), measure
