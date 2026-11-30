"""The eval CLI's refusals (M01 D18, REA-90). Nothing here reaches a database or provider."""

import io
import json
from pathlib import Path

import pytest

from evals import cli
from evals.experiment import EXPERIMENTS_DIR

LIVE_EXPERIMENT = EXPERIMENTS_DIR / "m01_baseline_baseten_live.yaml"
FAKE_EXPERIMENT = EXPERIMENTS_DIR / "m01_baseline.yaml"


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings for a live run; nothing connects (``execute`` is replaced)."""
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Replaces the part that opens the database and calls the model."""
    calls: list[object] = []

    def fake_execute(*args: object, **kwargs: object) -> int:
        calls.append((args, kwargs))
        return 0

    monkeypatch.setattr(cli, "execute", fake_execute)
    return calls


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_live_mode_without_allow_paid_refuses_before_running(executed: list[object]) -> None:
    code, _, err = _main("run", str(LIVE_EXPERIMENT), stdin=_Tty("yes\n"))
    assert code == 2
    assert "--allow-paid" in err
    assert executed == []


def test_live_mode_without_a_tty_refuses_even_with_allow_paid(executed: list[object]) -> None:
    code, _, err = _main("run", str(LIVE_EXPERIMENT), "--allow-paid", stdin=io.StringIO("yes\n"))
    assert code == 2
    assert "interactive terminal" in err
    assert executed == []


@pytest.mark.parametrize("answer", ["no\n", "y\n", "", "YES please\n"])
@pytest.mark.usefixtures("live_env")
def test_live_mode_runs_only_after_an_exact_yes(executed: list[object], answer: str) -> None:
    code, out, err = _main("run", str(LIVE_EXPERIMENT), "--allow-paid", stdin=_Tty(answer))
    assert code == 2
    assert "not confirmed" in err
    assert executed == []
    # The prompt shows what would be paid for.
    assert "baseten" in out
    assert "deepseek-ai/DeepSeek-V4.1-Flash-1017" in out
    assert "cases: 10" in out


@pytest.mark.usefixtures("live_env")
def test_live_mode_runs_after_confirmation(executed: list[object]) -> None:
    code, _, _ = _main("run", str(LIVE_EXPERIMENT), "--allow-paid", stdin=_Tty("yes\n"))
    assert code == 0
    assert len(executed) == 1


def test_a_missing_key_is_refused_before_the_confirmation_prompt(
    executed: list[object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    code, out, err = _main("run", str(LIVE_EXPERIMENT), "--allow-paid", stdin=_Tty("yes\n"))
    assert code == 2
    assert "APP_BASETEN_API_KEY" in err
    assert "Type 'yes'" not in out
    assert executed == []


def test_missing_settings_are_named_without_values(executed: list[object]) -> None:
    code, _, err = _main("run", str(FAKE_EXPERIMENT))
    assert code == 2
    assert "APP_DATABASE_URL" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_fake_mode_needs_no_flag_and_no_tty(executed: list[object]) -> None:
    code, out, _ = _main("run", str(FAKE_EXPERIMENT))
    assert code == 0
    assert len(executed) == 1
    assert "Type 'yes'" not in out


def test_an_invalid_case_fails_the_run_with_a_clear_message(
    tmp_path: Path, executed: list[object]
) -> None:
    dataset = tmp_path / "cases.jsonl"
    dataset.write_text(json.dumps({"id": "bad", "category": "first_message"}) + "\n")
    experiment = tmp_path / "experiment.yaml"
    experiment.write_text(
        FAKE_EXPERIMENT.read_text(encoding="utf-8").replace(
            "evals/datasets/workflow/baseline/dev/cases.jsonl", str(dataset)
        ),
        encoding="utf-8",
    )
    code, _, err = _main("run", str(experiment))
    assert code == 2
    assert "cases.jsonl:1" in err
    assert "candidate_message" in err
    assert executed == []


def test_an_unknown_scenario_is_refused_before_running(
    tmp_path: Path, executed: list[object]
) -> None:
    dataset = tmp_path / "cases.jsonl"
    case = {
        "id": "a",
        "category": "first_message",
        "description": "d",
        "candidate_message": "Hi",
        "scenario_id": "no-such-scenario",
    }
    dataset.write_text(json.dumps(case) + "\n")
    experiment = tmp_path / "experiment.yaml"
    experiment.write_text(
        FAKE_EXPERIMENT.read_text(encoding="utf-8").replace(
            "evals/datasets/workflow/baseline/dev/cases.jsonl", str(dataset)
        ),
        encoding="utf-8",
    )
    code, _, err = _main("run", str(experiment))
    assert code == 2
    assert "no-such-scenario" in err
    assert executed == []


def test_usage_errors_exit_with_2() -> None:
    with pytest.raises(SystemExit) as raised:
        _main("compare", str(FAKE_EXPERIMENT))
    assert raised.value.code == 2
