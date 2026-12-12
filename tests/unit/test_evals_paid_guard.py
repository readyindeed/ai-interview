"""The paid guard and the held-out split of ``run`` (REA-97, M07 D10, A8).

Nothing here reaches a database or a provider: the execute functions are
replaced. A refusal must come before them, so ``executed`` stays empty.
"""

import io
from pathlib import Path
from typing import Any

import pytest

from evals import cli
from evals.experiment import EXPERIMENTS_DIR

M01_LIVE = EXPERIMENTS_DIR / "m01_baseline_baseten_live.yaml"
M01_FAKE = EXPERIMENTS_DIR / "m01_baseline.yaml"
COMPARISON = EXPERIMENTS_DIR / "m02_single_vs_decision_first.yaml"
COMPARISON_LIVE = EXPERIMENTS_DIR / "m02_single_vs_decision_first_baseten_live.yaml"
JUDGE_FAKE = EXPERIMENTS_DIR / "m02_response_judge_fake.yaml"


class _Tty(io.StringIO):
    """A terminal: what an interactive shell gives."""

    def isatty(self) -> bool:
        return True


class _WindowsNul(io.StringIO):
    """``< NUL`` on Windows: the null device reports a terminal, but reads nothing
    (REA-45). The ``yes`` prompt is what stops it."""

    def __init__(self) -> None:
        super().__init__("")

    def isatty(self) -> bool:
        return True


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_execute(*args: object, **kwargs: object) -> int:
        calls.append({"args": args, "kwargs": kwargs})
        return 0

    monkeypatch.setattr(cli, "execute", fake_execute)
    monkeypatch.setattr(cli, "execute_comparison", fake_execute)
    return calls


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


# --- The paid guard ----------------------------------------------------------------------------


@pytest.mark.usefixtures("live_env")
def test_without_allow_paid_a_live_run_is_refused(executed: list[Any]) -> None:
    code, out, err = _main("run", str(COMPARISON_LIVE), stdin=_Tty("yes\n"))
    assert code == 2
    assert "--allow-paid" in err
    assert "Type 'yes'" not in out
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_without_confirmation_a_live_run_is_refused(executed: list[Any]) -> None:
    code, _, err = _main("run", str(COMPARISON_LIVE), "--allow-paid", stdin=_Tty("no\n"))
    assert code == 2
    assert "not confirmed" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_non_interactive_terminal_is_refused(executed: list[Any]) -> None:
    code, out, err = _main("run", str(COMPARISON_LIVE), "--allow-paid", stdin=io.StringIO("yes\n"))
    assert code == 2
    assert "interactive terminal" in err
    assert "Type 'yes'" not in out
    assert executed == []


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("experiment", [M01_LIVE, COMPARISON_LIVE], ids=["workflow", "comparison"])
def test_windows_nul_reports_a_terminal_but_is_still_refused(
    executed: list[Any], experiment: Path
) -> None:
    code, out, err = _main("run", str(experiment), "--allow-paid", stdin=_WindowsNul())
    assert code == 2
    assert "Type 'yes'" in out  # it got past the terminal check ...
    assert "not confirmed" in err  # ... and the empty read stopped it
    assert executed == []


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("experiment", [M01_LIVE, COMPARISON_LIVE], ids=["workflow", "comparison"])
def test_the_prompt_shows_calls_and_an_unknown_cost(executed: list[Any], experiment: Path) -> None:
    code, out, _ = _main("run", str(experiment), "--allow-paid", stdin=_Tty("yes\n"))
    assert code == 0
    assert "cases:" in out
    assert "estimated cost: unknown" in out
    assert "split: dev" in out


# --- The held-out split ------------------------------------------------------------------------


@pytest.mark.usefixtures("live_env")
def test_the_default_split_is_dev(executed: list[Any]) -> None:
    code, _, _ = _main("run", str(COMPARISON))
    assert code == 0
    experiment = executed[0]["args"][0]
    assert "/dev/" in experiment.dataset
    assert executed[0]["kwargs"]["heldout_confirmed"] is False


@pytest.mark.usefixtures("live_env")
def test_a_fake_heldout_run_needs_its_confirmation(executed: list[Any]) -> None:
    code, out, _ = _main("run", str(COMPARISON), "--split", "heldout", stdin=_Tty("heldout\n"))
    assert code == 0
    assert "HELD-OUT" in out
    experiment = executed[0]["args"][0]
    assert experiment.dataset == "evals/datasets/component/decision/heldout/cases.jsonl"
    assert len(executed[0]["args"][1]) == 8  # the held-out cases
    assert executed[0]["kwargs"]["heldout_confirmed"] is True


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("answer", ["", "yes\n", "held-out\n", "HELDOUT\n"])
def test_a_heldout_run_without_the_exact_word_is_refused(executed: list[Any], answer: str) -> None:
    code, _, err = _main("run", str(COMPARISON), "--split", "heldout", stdin=_Tty(answer))
    assert code == 2
    assert "held-out run not confirmed" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_heldout_run_without_a_terminal_is_refused(executed: list[Any]) -> None:
    code, _, err = _main(
        "run", str(COMPARISON), "--split", "heldout", stdin=io.StringIO("heldout\n")
    )
    assert code == 2
    assert "interactive terminal" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_live_heldout_run_needs_both_confirmations(executed: list[Any]) -> None:
    code, out, err = _main(
        "run", str(COMPARISON_LIVE), "--allow-paid", "--split", "heldout", stdin=_Tty("yes\n")
    )
    assert code == 2
    assert "Type 'yes'" in out
    assert "held-out run not confirmed" in err
    assert executed == []

    code, out, _ = _main(
        "run",
        str(COMPARISON_LIVE),
        "--allow-paid",
        "--split",
        "heldout",
        stdin=_Tty("yes\nheldout\n"),
    )
    assert code == 0
    assert "split: heldout" in out
    assert executed[0]["kwargs"]["heldout_confirmed"] is True


@pytest.mark.usefixtures("live_env")
def test_a_heldout_run_is_refused_without_a_heldout_split(executed: list[Any]) -> None:
    code, _, err = _main("run", str(M01_FAKE), "--split", "heldout", stdin=_Tty("heldout\n"))
    assert code == 2
    assert "no held-out split" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_judge_never_runs_on_heldout(executed: list[Any]) -> None:
    code, _, err = _main(
        "run",
        str(JUDGE_FAKE),
        "--judge",
        "response_quality@1",
        "--split",
        "heldout",
        stdin=_Tty("heldout\n"),
    )
    assert code == 2
    assert "judge" in err and "held-out" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_an_experiment_naming_a_heldout_dataset_is_refused(
    tmp_path: Path, executed: list[Any]
) -> None:
    """Otherwise the default dev run would run held-out cases with no confirmation."""
    experiment = tmp_path / "experiment.yaml"
    experiment.write_text(
        COMPARISON.read_text(encoding="utf-8").replace("/dev/", "/heldout/"), encoding="utf-8"
    )
    code, _, err = _main("run", str(experiment), stdin=_Tty("heldout\n"))
    assert code == 2
    assert "--split heldout" in err
    assert executed == []


def test_a_windows_dataset_path_is_split_like_a_posix_one() -> None:
    """An experiment written on Windows may use backslashes (REA-115)."""
    windows = "evals\\datasets\\component\\decision\\dev\\cases.jsonl"
    assert cli._split_dataset(windows, "dev") == windows
    assert (
        cli._split_dataset(windows, "heldout")
        == "evals/datasets/component/decision/heldout/cases.jsonl"
    )
    with pytest.raises(cli.RunRefused, match="--split heldout"):
        cli._split_dataset(windows.replace("\\dev\\", "\\heldout\\"), "dev")
