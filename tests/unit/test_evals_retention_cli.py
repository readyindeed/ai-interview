"""The eval CLI with the retention experiment (M03 D15; REA-57): wiring, refusals, result shape.

Nothing here reaches a database or a provider: the run itself is replaced, or
the result is built from runs made in memory.
"""

import io
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.content.loader import load_catalog
from app.interview.domain.decision import InterviewDecision
from evals import cli, retention
from evals.dataset import ContextRetentionCase, load_cases
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, ComparisonExperiment, load_experiment
from evals.runners.retention import FAKE_DECISION, RetentionRun

FAKE = EXPERIMENTS_DIR / "m03_context_retention.yaml"
LIVE = EXPERIMENTS_DIR / "m03_context_retention_baseten_live.yaml"
DEV = REPO_ROOT / "evals/datasets/workflow/context_retention/dev/cases.jsonl"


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

    monkeypatch.setattr(cli, "execute", fake_execute)
    monkeypatch.setattr(cli, "execute_comparison", fake_execute)
    monkeypatch.setattr(cli, "execute_retention", fake_execute)
    return calls


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def _experiment(path: Any = FAKE) -> ComparisonExperiment:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


def _cases() -> list[ContextRetentionCase]:
    return load_cases(DEV, ContextRetentionCase)


@pytest.mark.usefixtures("live_env")
def test_the_keyless_retention_run_goes_to_the_retention_runner(
    executed: list[dict[str, Any]],
) -> None:
    code, _, err = _main("run", str(FAKE))
    assert code == 0, err
    (call,) = executed
    experiment, cases = call["args"][:2]
    assert experiment.suite == "context_retention"
    assert [c.id for c in cases] == [c.id for c in _cases()]
    assert all(isinstance(c, ContextRetentionCase) for c in cases)
    assert "judge_name" not in call["kwargs"]


@pytest.mark.usefixtures("live_env")
def test_the_retention_judge_is_opt_in_by_its_own_name(executed: list[dict[str, Any]]) -> None:
    code, _, err = _main("run", str(FAKE), "--judge", "context_retention@1")
    assert code == 0, err
    assert executed[0]["kwargs"]["judge_name"] == "context_retention@1"


@pytest.mark.usefixtures("live_env")
@pytest.mark.parametrize(
    ("experiment", "judge"),
    [
        (FAKE, "response_quality@1"),
        (EXPERIMENTS_DIR / "m02_response_judge_fake.yaml", "context_retention@1"),
    ],
    ids=["retention-with-response-judge", "decision-with-retention-judge"],
)
def test_a_judge_of_the_other_suite_is_refused(
    executed: list[dict[str, Any]], experiment: Any, judge: str
) -> None:
    code, _, err = _main("run", str(experiment), "--judge", judge)
    assert code == 2
    assert "judge" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_live_retention_run_shows_summary_calls_and_pacing_before_the_yes(
    executed: list[dict[str, Any]],
) -> None:
    code, out, err = _main("run", str(LIVE), "--allow-paid", stdin=_Tty("no\n"))
    assert code == 2
    assert executed == []
    cases = _cases()
    summaries = sum(len(c.phases) for c in cases)
    assert f"cases: {len(cases)}" in out
    # full_history: one decision per case; phase_summaries: its summaries and a decision.
    assert f"calls: at least {2 * len(cases) + summaries}" in out
    assert f"{summaries} summary" in out
    assert "pacing: 8 s between runs" in out
    assert "not confirmed" in err


@pytest.mark.usefixtures("live_env")
def test_a_live_retention_run_without_allow_paid_is_refused(executed: list[dict[str, Any]]) -> None:
    code, _, err = _main("run", str(LIVE))
    assert code == 2
    assert "--allow-paid" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_the_live_judge_budget_must_cover_every_run(
    executed: list[dict[str, Any]], tmp_path: Any
) -> None:
    text = LIVE.read_text(encoding="utf-8").replace("max_calls: 8", "max_calls: 7")
    path = tmp_path / "live.yaml"
    path.write_text(text, encoding="utf-8")
    code, _, err = _main("run", str(path), "--allow-paid", "--judge", "context_retention@1")
    assert code == 2
    assert "judge call budget 7" in err


def _run(case: ContextRetentionCase, arm_index: int) -> RetentionRun:
    return RetentionRun(
        case=case,
        arm=_experiment().arms[arm_index],
        session_id=uuid.uuid4(),
        outcome="completed",
        calls=(),
        candidate_ids={},
        decision=InterviewDecision.model_validate_json(FAKE_DECISION),
    )


def test_the_result_names_the_suite_versions_and_each_arms_context() -> None:
    experiment = _experiment()
    cases = _cases()[:1]
    now = datetime.now(UTC)
    result = retention.build_retention_result(
        experiment=experiment,
        adapter="fake",
        catalog=load_catalog(),
        cases=cases,
        runs=[_run(cases[0], 0), _run(cases[0], 1)],
        started_at=now,
        finished_at=now,
    )
    assert result["kind"] == "context_retention"
    assert "wiring" in result["note"]
    versions = result["versions"]
    assert versions["arms"]["full-history"]["context"] == "full_history"
    assert versions["arms"]["phase-summaries"]["context"] == "phase_summaries"
    assert versions["arms"]["full-history"]["effective_reasoning_effort"] == {
        "decision": "not_applicable"
    }
    assert versions["arms"]["phase-summaries"]["effective_reasoning_effort"] == {
        "decision": "not_applicable",
        "summary": "not_applicable",
    }
    assert versions["summary_prompt"] == "summary@1"
    assert versions["max_output_tokens"] == {"decision": 1024, "summary": 2048}
    assert versions["dataset"]["case_count"] == 1
    assert set(result["arms"]) == {"full-history", "phase-summaries"}
    assert [c["arm"] for c in result["cases"]] == ["full-history", "phase-summaries"]
    assert result["cases"][0]["checks"][0]["name"] == "decision_completed"


def test_a_live_baseten_result_records_the_runtime_reasoning_setting_per_task() -> None:
    now = datetime.now(UTC)
    result = retention.build_retention_result(
        experiment=_experiment(LIVE),
        adapter="litellm",
        catalog=load_catalog(),
        cases=[],
        runs=[],
        started_at=now,
        finished_at=now,
    )
    arms = result["versions"]["arms"]
    assert arms["full-history"]["effective_reasoning_effort"] == {"decision": "provider_default"}
    assert arms["phase-summaries"]["effective_reasoning_effort"] == {
        "decision": "provider_default",
        "summary": "provider_default",
    }
    assert result["note"] is None
