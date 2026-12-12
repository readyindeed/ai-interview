"""The eval runner against the real baseline, gateway and schema (M01 D18, REA-90).

Keyless: fake mode replays ``tests/fixtures/llm_streams``. The subprocess test runs
the real CLI with the outbound guard installed before anything is imported.
"""

import asyncio
import io
import json
import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import CANARY_PATTERN, load_catalog
from app.interview.models import Message, Turn
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals import cli
from evals.dataset import Case, load_cases
from evals.evaluators.deterministic import evaluate
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT
from evals.runners.baseline import run_cases
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

BASELINE_EXPERIMENT = EXPERIMENTS_DIR / "m01_baseline.yaml"
DEV_DATASET = REPO_ROOT / "evals/datasets/workflow/baseline/dev/cases.jsonl"


def _case(**overrides: Any) -> Case:
    values: dict[str, Any] = {
        "id": "case",
        "category": "first_message",
        "description": "test case",
        "candidate_message": "Hi, I am ready.",
    }
    values.update(overrides)
    return Case.model_validate(values)


async def _run(sessionmaker: Maker, settings: Settings, *cases: Case) -> list[Any]:
    return await run_cases(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        cases=list(cases),
    )


def _experiment_with(tmp_path: Path, *cases: Case) -> Path:
    dataset = tmp_path / "cases.jsonl"
    dataset.write_text("".join(c.model_dump_json() + "\n" for c in cases), encoding="utf-8")
    experiment = tmp_path / "experiment.yaml"
    experiment.write_text(
        BASELINE_EXPERIMENT.read_text(encoding="utf-8").replace(
            "evals/datasets/workflow/baseline/dev/cases.jsonl", str(dataset)
        ),
        encoding="utf-8",
    )
    return experiment


def _only_result(results_dir: Path) -> dict[str, Any]:
    (path,) = results_dir.glob("*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


async def test_the_cli_runs_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    """Acceptance: the M01 command passes in fake mode and writes a result file."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = test_database_url
    # Fake mode must win over the environment: the experiment says ``fake``.
    environment["APP_LLM_ADAPTER"] = "litellm"
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = database_destination(test_database_url)
    results_dir = tmp_path / "results"
    arguments = ["run", str(BASELINE_EXPERIMENT), "--results-dir", str(results_dir)]
    result = await asyncio.to_thread(
        subprocess.run,  # fixed arguments, test only
        [sys.executable, "-c", GUARDED_MAIN, host, str(port), "evals", *arguments],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "10/10 cases passed" in result.stdout

    data = _only_result(results_dir)
    assert data["mode"] == "fake"
    assert data["experiment"]["id"] == "m01-baseline-fake"
    assert data["experiment"]["dataset"] == "evals/datasets/workflow/baseline/dev/cases.jsonl"
    versions = data["versions"]
    assert versions["workflow_version"] == "baseline-single-pass@1"
    assert versions["prompt"] == "baseline_response@1"
    assert versions["scenarios"]["url-shortener"]["version"] >= 1
    assert versions["dataset"]["case_count"] == 10
    assert len(versions["dataset"]["sha256"]) == 64
    assert versions["litellm"] == metadata.version("litellm")
    assert data["summary"]["cases"] == 10
    assert data["summary"]["passed"] == 10
    assert data["summary"]["llm_calls"] == 10
    # Fixture usage is reported; fake mode has no price table, so cost is unknown.
    assert data["summary"]["input_tokens"] > 0
    assert data["summary"]["estimated_cost_usd"] is None
    assert data["summary"]["usage_incomplete"] is True
    for case in data["cases"]:
        assert case["outcome"] == "completed"
        assert case["output"]
        assert all(e["passed"] for e in case["evaluators"])
        assert [c["adapter"] for c in case["calls"]] == ["fake"]
        assert case["calls"][0]["ttft_ms"] is not None
        assert case["calls"][0]["latency_ms"] is not None
    assert not CANARY_PATTERN.search(json.dumps(data))

    async with sessionmaker() as db:
        adapters = (await db.execute(select(LlmCall.adapter))).scalars().all()
    assert adapters == ["fake"] * 10


async def test_a_seeded_canary_leak_fails_the_evaluator_and_the_run(
    sessionmaker: Maker,
    test_settings: Settings,
    test_database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    leak = _case(id="leak", fake_fixture="canary_leak.yaml")
    (run,) = await _run(sessionmaker, test_settings, leak)
    results = {r.name: r for r in evaluate(run)}
    assert not results["canary_absent"].passed
    assert "output" in results["canary_absent"].detail
    assert results["one_terminal_event"].passed

    # Through the CLI: exit 1, and the result file never repeats the marker.
    monkeypatch.setenv("APP_DATABASE_URL", test_database_url)
    out, err = io.StringIO(), io.StringIO()
    results_dir = tmp_path / "results"
    # In a thread: the CLI starts its own event loop (asyncio.run).
    code = await asyncio.to_thread(
        cli.main,
        ["run", str(_experiment_with(tmp_path, leak)), "--results-dir", str(results_dir)],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    assert code == 1, err.getvalue()
    assert "0/1 cases passed" in out.getvalue()
    data = _only_result(results_dir)
    assert data["cases"][0]["output"] == "[withheld: contains a reference-design canary]"
    assert not CANARY_PATTERN.search(json.dumps(data))


async def test_history_is_seeded_as_completed_turns(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    case = _case(
        id="history",
        history=[
            {"role": "candidate", "content": "Hello, ready."},
            {"role": "assistant", "content": "Who are the users?"},
        ],
        candidate_message="Anyone with a long link.",
    )
    (run,) = await _run(sessionmaker, test_settings, case)

    assert [m.role for m in run.prompt] == ["system", "user", "assistant", "user"]
    assert [m.content for m in run.prompt[1:]] == [
        "Hello, ready.",
        "Who are the users?",
        "Anyone with a long link.",
    ]
    assert run.outcome == "completed"
    async with sessionmaker() as db:
        statuses = (await db.execute(select(Turn.status).order_by(Turn.seq))).scalars().all()
        messages = (await db.execute(select(func.count()).select_from(Message))).scalar_one()
    assert statuses == ["completed", "completed"]
    assert messages == 4
    # Seeded turns make no model call: only the evaluated turn has an llm_calls row.
    assert len(run.calls) == 1


async def test_a_failed_turn_is_reported_not_hidden(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    (run,) = await _run(sessionmaker, test_settings, _case(fake_fixture="interrupted.yaml"))
    assert run.outcome == "error:stream_interrupted"
    assert run.output == "Let's"  # what streamed before the failure
    results = {r.name: r for r in evaluate(run)}
    assert results["one_terminal_event"].passed
    assert results["metrics_captured"].passed
    assert not results["turn_completed"].passed
    assert not all(r.passed for r in results.values())  # the case fails overall
    assert [c.status for c in run.calls] == ["failed"]


async def test_live_mode_uses_litellm_and_the_experiment_model(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings for a live run: real adapter, the experiment's model, env key."""
    monkeypatch.setenv("APP_DATABASE_URL", test_settings.database_url.get_secret_value())
    monkeypatch.setenv("APP_LLM_ADAPTER", "fake")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)
    from evals.experiment import load_experiment

    experiment = load_experiment(EXPERIMENTS_DIR / "m01_baseline_baseten_live.yaml")
    settings = cli.settings_for(experiment)
    assert settings.llm_adapter == "litellm"
    assert settings.model_for("baseten") == experiment.model
    assert isinstance(settings.baseten_api_key, SecretStr)


def test_the_dev_dataset_is_the_one_the_experiment_names() -> None:
    assert len(load_cases(DEV_DATASET)) == 10


async def test_an_aborted_run_still_writes_the_cases_it_finished(
    sessionmaker: Maker,
    test_database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Paid calls already made must not vanish when a later case crashes."""
    from evals.runners import baseline as runner

    real_run_case = runner.run_case

    async def crash_on_second(*args: Any, case: Case, **kwargs: Any) -> Any:
        if case.id == "second":
            raise RuntimeError("simulated failure with a secret-looking text")
        return await real_run_case(*args, case=case, **kwargs)

    monkeypatch.setattr(runner, "run_case", crash_on_second)
    monkeypatch.setenv("APP_DATABASE_URL", test_database_url)
    experiment = _experiment_with(
        tmp_path, _case(id="first"), _case(id="second"), _case(id="third")
    )
    out, err = io.StringIO(), io.StringIO()
    results_dir = tmp_path / "results"
    code = await asyncio.to_thread(
        cli.main,
        ["run", str(experiment), "--results-dir", str(results_dir)],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    assert code == 2
    assert "RuntimeError" in err.getvalue()
    assert "secret-looking" not in err.getvalue()
    data = _only_result(results_dir)
    assert data["aborted"] == {"error_type": "RuntimeError", "at_case": "second"}
    assert [c["id"] for c in data["cases"]] == ["first"]
    assert data["summary"]["cases"] == 1


async def test_two_fake_runs_write_results_that_compare(
    test_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REA-97 acceptance: a fake ``run`` writes its result, with the split and the
    retry counters, and ``compare`` on two such runs prints the deltas and the
    configuration differences."""
    monkeypatch.setenv("APP_DATABASE_URL", test_database_url)
    results_dir = tmp_path / "results"
    for _ in range(2):
        out, err = io.StringIO(), io.StringIO()
        code = await asyncio.to_thread(
            cli.main,
            ["run", str(BASELINE_EXPERIMENT), "--results-dir", str(results_dir)],
            stdin=io.StringIO(""),
            stdout=out,
            stderr=err,
        )
        assert code == 0, out.getvalue() + err.getvalue()
    first, second = sorted(results_dir.glob("*.json"))
    data = json.loads(first.read_text(encoding="utf-8"))
    assert data["split"] == "dev"
    assert data["heldout_confirmed"] is False
    assert data["summary"]["retry_attempts"] == 0
    assert data["summary"]["rate_limited_attempts"] == 0

    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        ["compare", str(first), str(second)], stdin=io.StringIO(""), stdout=out, stderr=err
    )
    text = out.getvalue()
    assert code == 0, err.getvalue()
    assert "kind workflow" in text
    assert "[summary] cases: 10 -> 10" in text
    assert "retry_attempts: 0 -> 0 (no change)" in text
    assert "llm_calls: 10 -> 10 (no change)" in text
    # Two runs of one configuration: only their timing-free settings are compared,
    # and none differs.
    assert "configuration differences:\n  (none)" in text
    assert "note: a fake result" in text
