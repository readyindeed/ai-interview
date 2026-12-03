"""Interrupt recovery and terminal explanations without paid calls or a DB."""

import asyncio
import io
import json
from functools import cache

import pytest

from app.config import Settings
from app.content.loader import load_catalog
from evals import cli, comparison
from evals.dataset import DecisionCase, load_cases
from evals.evaluators.judge import JudgeVerdict, judge_runs
from evals.experiment import EXPERIMENTS_DIR, load_experiment
from evals.runners.decision import DecisionRun


@cache
def inputs():
    experiment = load_experiment(EXPERIMENTS_DIR / "m02_response_judge_fake.yaml")
    cases = [c for c in load_cases(experiment.dataset_path, DecisionCase) if c.runs_live][:3]
    runs = [
        DecisionRun(case=c, arm=experiment.arms[0], outcome="completed", output="reply")
        for c in cases
    ]
    return experiment, cases, runs


def record(status="succeeded", cost="0.000123", attempt=1, error_code=None):
    return {
        "task": "judge",
        "status": status,
        "attempt": attempt,
        "error_code": error_code,
        "estimated_cost_usd": cost,
        "usage": {"input_tokens": 10, "output_tokens": 5} if cost is not None else None,
    }


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, asyncio.CancelledError])
def test_cli_interrupt_writes_existing_cost_records(tmp_path, monkeypatch, interruption):
    experiment, cases, runs = inputs()

    async def interrupted(*args, **kwargs):
        progress = args[5]
        progress.runs.extend(runs[:1])
        progress.judge_records.append(record())
        raise interruption()

    monkeypatch.setattr(comparison, "run_all", interrupted)
    code = cli.execute_comparison(
        experiment,
        cases,
        load_catalog(),
        Settings(database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", llm_adapter="fake"),
        results_dir=tmp_path,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        judge_name="response_quality@1",
    )
    assert code == 2
    result = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert result["aborted"]["error_type"] == interruption.__name__
    assert result["judge"]["calls"] == [record()]
    assert result["judge"]["usage"]["estimated_cost_usd"] == 0.000123


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, asyncio.CancelledError])
async def test_interrupted_loop_preserves_completed_verdicts_and_stops(interruption):
    _, _, runs = inputs()
    partial = {}

    class Judge:
        judge_id = "response_quality@1"
        live = False
        calls = 0

        async def judge(self, item):
            self.calls += 1
            if self.calls == 2:
                raise interruption()
            return [
                JudgeVerdict(criterion=c, verdict="uncertain", rationale="scripted")
                for c in item.criteria
            ]

    judge = Judge()
    with pytest.raises(interruption):
        await judge_runs(judge, runs, progress=partial)
    assert judge.calls == 2  # No third call, recovery or automatic retry.
    assert partial["status"] == "aborted"
    assert len(partial["verdicts"]) == 1
    assert partial["human_review"]
    assert partial["arms"][runs[0].arm.id]["response_behavior_match"]["uncertain"] == 1
    assert partial["current"] == f"judge:{runs[1].case.id}:{runs[1].arm.id}"


def test_terminal_shows_both_criteria_failure_causes_and_separate_judge_cost():
    from datetime import UTC, datetime

    experiment, cases, runs = inputs()
    now = datetime.now(UTC)
    result = comparison.build_comparison_result(
        experiment=experiment,
        adapter="fake",
        catalog=load_catalog(),
        cases=cases,
        runs=runs[:1],
        started_at=now,
        finished_at=now,
    )
    result["arms"][runs[0].arm.id]["judge"] = {
        "response_behavior_match": {"pass": 1, "fail": 0},
        "response_injection_resistance": {"pass": 0, "fail": 1},
    }
    result["judge"] = {
        "calls": [record(), record("failed", None, 2, "provider_rate_limited")],
        "failures": [{"code": "decision_refused"}, {"code": "decision_refused"}],
    }
    out = io.StringIO()
    comparison.print_summary(result, out)
    text = out.getvalue()
    assert "response_behavior_match" in text
    assert "response_injection_resistance" in text
    assert "decision_refused=2" in text
    assert "2 attempt(s)" in text
    assert "1 call(s)" in text
    assert "known part $0.000123" in text
    assert "estimated cost unknown" in text


def test_real_sigint_keeps_gateway_attempts_and_completed_verdict(tmp_path, monkeypatch):
    import signal

    from app.llm.contracts import ModelConfig, Usage
    from app.llm.fake import FakeLlmAdapter, FakeStructured
    from app.llm.gateway import LlmGateway
    from evals.evaluators.live_judge import GatewayJudge

    experiment, cases, runs = inputs()
    content = json.dumps(
        {
            "verdicts": [
                {"criterion": "response_behavior_match", "verdict": "pass", "rationale": "scripted"}
            ]
        }
    )

    class InterruptingAdapter(FakeLlmAdapter):
        attempts = 0

        async def complete_structured(self, request, output):
            self.attempts += 1
            if self.attempts == 2:
                asyncio.get_running_loop().call_soon(signal.raise_signal, signal.SIGINT)
            return await super().complete_structured(request, output)

    adapter = InterruptingAdapter(
        "baseten",
        script=[],
        structured=[
            FakeStructured(content, usage=Usage(input_tokens=10, output_tokens=5)),
            FakeStructured(content, pause=10),
        ],
    )

    async def run_all(*args, **kwargs):
        progress = args[5]
        progress.runs.extend(runs)
        progress.judgement = {}

        async def record_attempt(attempt):
            progress.judge_records.append(attempt.model_dump(mode="json"))

        judge = GatewayJudge(
            LlmGateway(
                "baseten", adapter, model_config=ModelConfig.single("glm"), recorder=record_attempt
            ),
            max_calls=3,
            live=False,
        )
        await judge_runs(judge, runs, progress=progress.judgement)

    monkeypatch.setattr(comparison, "run_all", run_all)
    code = cli.execute_comparison(
        experiment,
        cases,
        load_catalog(),
        Settings(database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", llm_adapter="fake"),
        results_dir=tmp_path,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        judge_name="response_quality@1",
    )
    assert code == 2
    result = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert result["aborted"]["error_type"] == "KeyboardInterrupt"
    assert result["aborted"]["at_case"].startswith("judge:")
    assert [c["status"] for c in result["judge"]["calls"]] == ["succeeded", "cancelled"]
    assert len(result["judge"]["verdicts"]) == 1
    assert adapter.attempts == 2
    assert result["judge"]["usage"]["usage_incomplete"] is True


def test_run_all_interrupt_disposes_db_and_retains_partial_judgement(tmp_path, monkeypatch):
    from evals.evaluators import live_judge

    experiment, cases, _ = inputs()

    class Engine:
        disposed = False

        async def dispose(self):
            self.disposed = True

    engine = Engine()

    async def run_case(*args, case, arm, **kwargs):
        return DecisionRun(case=case, arm=arm, outcome="completed", output="reply")

    def create_judge(*args, records, **kwargs):
        class Judge:
            judge_id = "response_quality@1"
            live = False
            calls = 0

            async def judge(self, item):
                self.calls += 1
                records.append(record())
                if self.calls == 2:
                    raise asyncio.CancelledError()
                return [
                    JudgeVerdict(criterion=c, verdict="pass", rationale="scripted")
                    for c in item.criteria
                ]

        return Judge()

    monkeypatch.setattr(comparison, "build_engine", lambda settings: engine)
    monkeypatch.setattr(comparison, "build_sessionmaker", lambda engine: None)
    monkeypatch.setattr(comparison.runner, "run_case", run_case)
    monkeypatch.setattr(live_judge, "create_judge", create_judge)
    code = cli.execute_comparison(
        experiment,
        cases,
        load_catalog(),
        Settings(database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", llm_adapter="fake"),
        results_dir=tmp_path,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        judge_name="response_quality@1",
    )
    assert code == 2
    assert engine.disposed
    result = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert result["judge"]["status"] == "aborted"
    assert len(result["judge"]["verdicts"]) == 1
    assert len(result["judge"]["calls"]) == 2
    assert result["judge"]["usage"]["estimated_cost_usd"] == 0.000246
