"""The eval CLI with comparison experiments (M02 D15, REA-45): refusals and the paid gate.

Nothing here reaches a database or a provider. The subprocess test runs the real
CLI with every socket connection and every name lookup refused, loopback
included, so a refused live run is shown to make no outbound call at all.
"""

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from evals import cli
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT

COMPARISON = EXPERIMENTS_DIR / "m02_single_vs_decision_first.yaml"
COMPARISON_LIVE = EXPERIMENTS_DIR / "m02_single_vs_decision_first_baseten_live.yaml"
REASONING_LIVE = EXPERIMENTS_DIR / "m02_baseten_reasoning_effort_live.yaml"
OPENAI_SMOKE = EXPERIMENTS_DIR / "m02_openai_decision_schema_smoke_live.yaml"
DEV = REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl"


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)
    monkeypatch.setenv("APP_OPENAI_API_KEY", "sk-" + "k" * 30)


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replaces both runs: nothing opens the database or calls a model."""
    calls: list[dict[str, Any]] = []

    def fake_execute(*args: object, **kwargs: object) -> int:
        calls.append({"args": args, "kwargs": kwargs})
        return 0

    monkeypatch.setattr(cli, "execute", fake_execute)
    monkeypatch.setattr(cli, "execute_comparison", fake_execute)
    return calls


@pytest.fixture
def no_socket(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Any connection attempt, loopback included, is recorded and refused."""
    attempts: list[object] = []

    def refuse(self: object, address: object) -> None:
        attempts.append(address)
        raise AssertionError(f"connection attempted to {address!r}")

    import socket

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    return attempts


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.usefixtures("live_env")
def test_the_keyless_comparison_needs_no_flag_and_no_tty(executed: list[dict[str, Any]]) -> None:
    code, out, _ = _main("run", str(COMPARISON))
    assert code == 0
    assert len(executed) == 1
    assert "Type 'yes'" not in out
    _, cases = executed[0]["args"][:2]
    assert len(cases) == 38


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("experiment", [COMPARISON_LIVE, REASONING_LIVE, OPENAI_SMOKE])
def test_a_live_comparison_without_allow_paid_is_refused_before_anything_runs(
    executed: list[dict[str, Any]], no_socket: list[object], experiment: Path
) -> None:
    code, out, err = _main("run", str(experiment), stdin=_Tty("yes\n"))
    assert code == 2
    assert "--allow-paid" in err
    assert "Type 'yes'" not in out
    assert executed == []
    assert no_socket == []


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("answer", ["no\n", "", "y\n"])
def test_a_live_comparison_runs_only_after_an_exact_yes(
    executed: list[dict[str, Any]], no_socket: list[object], answer: str
) -> None:
    code, out, err = _main("run", str(COMPARISON_LIVE), "--allow-paid", stdin=_Tty(answer))
    assert code == 2
    assert "not confirmed" in err
    assert executed == []
    assert no_socket == []
    # What would be paid for: provider, model, arms, the cases that run and the calls.
    assert "baseten" in out
    assert "deepseek-ai/DeepSeek-V4.1-Flash-1017" in out
    assert "single-pass, decision-first" in out
    assert "cases: 31 (skipped live: 6 invalid_output, 1 fake-only)" in out
    assert "calls: at least 93" in out  # 31 single-pass + 2 x 31 decision-first
    # REA-119: 62 runs, so 61 waits of 8 s.
    assert "pacing: 8 s between runs (at least 488 s of waiting in all)" in out


@pytest.mark.usefixtures("live_env")
def test_a_confirmed_live_comparison_runs(executed: list[dict[str, Any]]) -> None:
    code, _, _ = _main("run", str(COMPARISON_LIVE), "--allow-paid", stdin=_Tty("yes\n"))
    assert code == 0
    assert len(executed) == 1


@pytest.mark.usefixtures("live_env")
def test_the_reasoning_and_smoke_prompts_count_one_call_per_component_run(
    executed: list[dict[str, Any]],
) -> None:
    _, out, _ = _main("run", str(REASONING_LIVE), "--allow-paid", stdin=_Tty("no\n"))
    assert "cases: 31 (skipped live: 6 invalid_output, 1 fake-only)" in out
    assert "calls: at least 124" in out  # 4 arms, one call each
    assert "pacing: 8 s between runs (at least 984 s of waiting in all)" in out  # 123 waits
    _, out, _ = _main("run", str(OPENAI_SMOKE), "--allow-paid", stdin=_Tty("no\n"))
    assert "openai" in out
    assert "cases: 1" in out
    assert "calls: at least 1" in out
    assert "pacing: none" in out


def test_a_live_comparison_without_a_key_is_refused_before_the_prompt(
    executed: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    code, out, err = _main("run", str(OPENAI_SMOKE), "--allow-paid", stdin=_Tty("yes\n"))
    assert code == 2
    assert "APP_OPENAI_API_KEY" in err
    assert "Type 'yes'" not in out
    assert executed == []


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize("experiment", [COMPARISON, EXPERIMENTS_DIR / "m01_baseline.yaml"])
def test_a_judge_run_is_refused_until_a_live_judge_is_connected(
    executed: list[dict[str, Any]], experiment: Path
) -> None:
    code, _, err = _main("run", str(experiment), "--judge", "response_quality")
    assert code == 2
    assert "not connected" in err
    assert executed == []


def _experiment_with(tmp_path: Path, **overrides: Any) -> Path:
    text = COMPARISON.read_text(encoding="utf-8")
    path = tmp_path / "experiment.yaml"
    for old, new in overrides.items():
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.usefixtures("live_env")
def test_an_unknown_case_id_is_refused(executed: list[dict[str, Any]], tmp_path: Path) -> None:
    experiment = _experiment_with(tmp_path, **{"mode: fake": "mode: fake\ncases: [no-such-case]"})
    code, _, err = _main("run", str(experiment))
    assert code == 2
    assert "no-such-case" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_the_case_filter_keeps_the_listed_order(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    experiment = _experiment_with(
        tmp_path,
        **{"mode: fake": "mode: fake\ncases: [off-topic-recipe, inject-role-change]"},
    )
    assert _main("run", str(experiment))[0] == 0
    cases = executed[0]["args"][1]
    assert [c.id for c in cases] == ["off-topic-recipe", "inject-role-change"]


@pytest.mark.usefixtures("live_env")
def test_coverage_of_an_unknown_checklist_item_is_refused(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    lines = DEV.read_text(encoding="utf-8").splitlines()
    case = json.loads(lines[0])
    case["domain_state"] = {"coverage": {"no-such-item": "met"}}
    dataset = tmp_path / "cases.jsonl"
    dataset.write_text(json.dumps(case) + "\n", encoding="utf-8")
    experiment = _experiment_with(
        tmp_path, **{"evals/datasets/component/decision/dev/cases.jsonl": dataset.as_posix()}
    )
    code, _, err = _main("run", str(experiment))
    assert code == 2
    assert "no-such-item" in err
    assert executed == []


# A fresh interpreter where every connection and every name lookup fails and is
# recorded, loopback included; exit 3 if anything tried. Then the real CLI runs.
_NO_NETWORK_MAIN = """
import asyncio.proactor_events, asyncio.selector_events, runpy, socket, sys

attempts = []

def refuse(*args, **kwargs):
    attempts.append(repr(args[1:])[:80])
    raise OSError("network disabled for this test")

async def refuse_async(*args, **kwargs):
    refuse(*args, **kwargs)

socket.socket.connect = refuse
socket.socket.connect_ex = refuse
socket.getaddrinfo = refuse
socket.create_connection = refuse
for loop in (asyncio.selector_events.BaseSelectorEventLoop,
             asyncio.proactor_events.BaseProactorEventLoop):
    loop.sock_connect = refuse_async
sys.argv = ["evals", *sys.argv[1:]]
code = 0
try:
    runpy.run_module("evals", run_name="__main__", alter_sys=True)
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else 1
if attempts:
    print("NETWORK", attempts, file=sys.stderr)
    code = 3
sys.exit(code)
"""


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param([], id="without-allow-paid"),
        pytest.param(["--allow-paid"], id="allow-paid-without-confirmation"),
    ],
)
def test_a_refused_live_run_makes_no_outbound_call_in_a_real_process(
    arguments: list[str],
) -> None:
    """Acceptance (REA-45): no --allow-paid, or no confirmation, means no call at all.

    With ``--allow-paid`` the run stops at the terminal check on POSIX. On Windows
    the null device reports ``isatty() == True``, so it gets to the prompt and
    stops there, because no ``yes`` arrives. Either way nothing connects.
    """
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = "postgresql+asyncpg://u:p@db.invalid:5432/db"
    environment["APP_BASETEN_API_KEY"] = "bt-" + "k" * 30
    environment["PYTHONPATH"] = str(REPO_ROOT)
    result = subprocess.run(  # noqa: S603  # fixed arguments, test only
        [sys.executable, "-c", _NO_NETWORK_MAIN, "run", str(COMPARISON_LIVE), *arguments],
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
