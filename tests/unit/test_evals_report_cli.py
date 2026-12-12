"""The eval CLI with the report experiments (M06 D16, A15; REA-79).

Nothing here reaches a database or a provider: every run is replaced, and the
real-process test refuses every connection.
"""

import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app.content.loader import load_catalog
from evals import cli
from evals.dataset import ReportCase, ReportCriterionCase, load_cases
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, ComparisonExperiment, load_experiment
from tests.unit.test_evals_comparison_cli import _NO_NETWORK_MAIN

WORKFLOW = EXPERIMENTS_DIR / "m06_report_single_vs_parallel.yaml"
WORKFLOW_LIVE = EXPERIMENTS_DIR / "m06_report_single_vs_parallel_baseten_live.yaml"
COMPONENT = EXPERIMENTS_DIR / "m06_report_anchored_vs_unanchored.yaml"
COMPONENT_LIVE = EXPERIMENTS_DIR / "m06_report_anchored_vs_unanchored_baseten_live.yaml"
JUDGE = "report_evidence_support@1"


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

    for name in (
        "execute",
        "execute_comparison",
        "execute_retention",
        "execute_grounding",
        "execute_report",
    ):
        monkeypatch.setattr(cli, name, fake_execute)
    return calls


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def _experiment(path: Path) -> ComparisonExperiment:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


def _worst_case(path: Path) -> int:
    experiment = _experiment(path)
    if experiment.suite == "report_criterion":
        return len(load_cases(experiment.dataset_path, ReportCriterionCase)) * 2 * 8
    criteria = len(load_catalog().get("url-shortener").rubric.criteria)  # type: ignore[union-attr]
    return len(load_cases(experiment.dataset_path, ReportCase)) * criteria * 2 * 8


@pytest.mark.parametrize("path", [WORKFLOW, COMPONENT], ids=["report", "report_criterion"])
def test_the_report_suites_use_the_evidence_support_judge(path: Path) -> None:
    assert cli.SUITE_JUDGES[_experiment(path).suite] == JUDGE


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("path", [WORKFLOW, COMPONENT], ids=["report", "report_criterion"])
def test_a_fake_report_run_goes_to_the_report_executor(
    executed: list[dict[str, Any]], path: Path
) -> None:
    code, _, err = _main("run", str(path))
    assert code == 0, err
    assert len(executed) == 1
    cases = executed[0]["args"][1]
    assert cases and {case.scenario_id for case in cases} == {"url-shortener"}


@pytest.mark.parametrize(
    "path", [WORKFLOW, COMPONENT, WORKFLOW_LIVE, COMPONENT_LIVE], ids=lambda p: p.stem
)
def test_the_configured_judge_budget_covers_the_worst_case(path: Path) -> None:
    experiment = _experiment(path)
    assert experiment.judge is not None
    assert experiment.judge.max_calls >= _worst_case(path)


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("path", [WORKFLOW, COMPONENT], ids=["report", "report_criterion"])
def test_a_judge_budget_below_the_worst_case_is_refused_before_any_call(
    executed: list[dict[str, Any]], path: Path, tmp_path: Path
) -> None:
    """Acceptance (REA-79): 8 judge calls per criterion result must fit max_calls."""
    worst = _worst_case(path)
    text = path.read_text(encoding="utf-8")
    configured = _experiment(path).judge.max_calls  # type: ignore[union-attr]
    smaller = tmp_path / path.name
    smaller.write_text(
        text.replace(f"max_calls: {configured}", f"max_calls: {worst - 1}"), encoding="utf-8"
    )
    code, _, err = _main("run", str(smaller), "--judge", JUDGE)
    assert code == 2
    assert f"judge call budget {worst - 1}" in err
    assert f"{worst} calls" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("path", [WORKFLOW_LIVE, COMPONENT_LIVE], ids=lambda p: p.stem)
def test_a_live_report_run_without_allow_paid_is_refused(
    executed: list[dict[str, Any]], path: Path
) -> None:
    code, _, err = _main("run", str(path))
    assert code == 2
    assert "--allow-paid" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_live_report_run_shows_its_calls_and_judge_before_the_yes(
    executed: list[dict[str, Any]],
) -> None:
    code, out, err = _main(
        "run", str(WORKFLOW_LIVE), "--allow-paid", "--judge", JUDGE, stdin=_Tty("no\n")
    )
    assert code == 2
    assert executed == []
    sessions = len(load_cases(_experiment(WORKFLOW_LIVE).dataset_path, ReportCase))
    criteria = len(load_catalog().get("url-shortener").rubric.criteria)  # type: ignore[union-attr]
    assert "PAID" in out
    assert "parallel (parallel, anchors included)" in out
    assert "single-pass (single_pass, anchors included)" in out
    assert f"cases: {sessions} (report, dev)" in out
    # Parallel: one call per criterion plus synthesis; single pass: two.
    assert f"at least {sessions * (criteria + 1) + sessions * 2} report call(s)" in out
    assert f"judge: {JUDGE}" in out
    assert f"at most {_worst_case(WORKFLOW_LIVE)} logical calls" in out
    assert "call pacing: 4 s between call starts inside a run" in out
    assert "not confirmed" in err


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param([], id="without-allow-paid"),
        pytest.param(["--allow-paid"], id="allow-paid-without-confirmation"),
    ],
)
@pytest.mark.parametrize("path", [WORKFLOW_LIVE, COMPONENT_LIVE], ids=lambda p: p.stem)
def test_a_refused_live_report_run_makes_no_outbound_call_in_a_real_process(
    arguments: list[str], path: Path
) -> None:
    """Acceptance (REA-79): no --allow-paid, or no "yes", means no call at all."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = "postgresql+asyncpg://u:p@db.invalid:5432/db"
    environment["APP_BASETEN_API_KEY"] = "bt-" + "k" * 30
    environment["PYTHONPATH"] = str(REPO_ROOT)
    result = subprocess.run(  # noqa: S603  # fixed arguments, test only
        [sys.executable, "-c", _NO_NETWORK_MAIN, "run", str(path), *arguments],
        cwd=REPO_ROOT,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "NETWORK" not in result.stderr
    if not arguments:
        assert "--allow-paid" in result.stderr
        assert "Type 'yes'" not in result.stdout
    else:
        assert "interactive terminal" in result.stderr or "not confirmed" in result.stderr
