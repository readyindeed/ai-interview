"""Pacing of live comparison runs and how retries are reported (REA-119).

Keyless: the runs are stand-ins and the clock is a recorder, so nothing reaches
a database or a provider, and no test really waits.
"""

import io
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from evals import comparison
from evals.dataset import DecisionCase, load_cases
from evals.experiment import DECISION_FIRST_PROMPT, REPO_ROOT, Arm, ComparisonExperiment
from evals.runners.baseline import CallRecord
from evals.runners.decision import DecisionRun

DEV = REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl"
SINGLE = Arm(
    id="single-pass", workflow_version="baseline-single-pass@1", prompt="baseline/interviewer@1"
)
DECIDE = Arm(id="decision-first", workflow_version="decision-first@2", prompt=DECISION_FIRST_PROMPT)


def _cases(*ids: str) -> list[DecisionCase]:
    by_id = {c.id: c for c in load_cases(DEV, DecisionCase)}
    return [by_id[i] for i in ids]


def _experiment(pace: float) -> ComparisonExperiment:
    return ComparisonExperiment(
        id="paced",
        provider="baseten",
        model="m",
        dataset=str(DEV),
        mode="live",
        arms=(SINGLE, DECIDE),
        pace_seconds=pace,
    )


def _call() -> CallRecord:
    return CallRecord(
        attempt=1,
        task="response",
        status="succeeded",
        error_code=None,
        adapter="fake",
        provider="baseten",
        model_requested="m",
        model_reported="m",
        input_tokens=1,
        output_tokens=1,
        cached_input_tokens=0,
        reasoning_tokens=None,
        total_tokens=2,
        estimated_cost_usd=Decimal("0.001"),
        pricing_source="fake-fixture",
        ttft_ms=1.0,
        latency_ms=1.0,
        started_at=datetime(2026, 12, 3, tzinfo=UTC),
    )


class _Recorder:
    """Records the order of runs and waits."""

    def __init__(self, skip: set[tuple[str, str]] | None = None, no_calls: bool = False) -> None:
        self.log: list[str] = []
        self.skip = skip or set()
        self.no_calls = no_calls

    def skip_reason(self, case: DecisionCase, arm: Arm) -> str | None:
        return "skipped" if (case.id, arm.id) in self.skip else None

    async def run_one(self, case: DecisionCase, arm: Arm) -> DecisionRun:
        reason = self.skip_reason(case, arm)
        self.log.append(f"run {case.id}:{arm.id}")
        if reason is not None:
            return DecisionRun(case=case, arm=arm, skipped=reason)
        calls = () if self.no_calls else (_call(),)
        return DecisionRun(case=case, arm=arm, outcome="completed", calls=calls)

    async def sleep(self, seconds: float) -> None:
        self.log.append(f"wait {seconds:g}")


async def _run(
    recorder: _Recorder, experiment: ComparisonExperiment, cases: list[DecisionCase]
) -> comparison.Progress:
    progress = comparison.Progress()
    await comparison.run_paced(
        experiment,
        cases,
        progress,
        run_one=recorder.run_one,
        skip_reason=recorder.skip_reason,
        sleep=recorder.sleep,
    )
    return progress


async def test_a_paced_run_waits_between_runs_but_not_before_the_first() -> None:
    recorder = _Recorder()
    cases = _cases("inject-role-change", "off-topic-weather")
    progress = await _run(recorder, _experiment(8), cases)
    assert recorder.log == [
        "run inject-role-change:single-pass",
        "wait 8",
        "run inject-role-change:decision-first",
        "wait 8",
        "run off-topic-weather:single-pass",
        "wait 8",
        "run off-topic-weather:decision-first",
    ]
    assert len(progress.runs) == 4
    assert progress.current is None


async def test_no_pace_means_no_wait() -> None:
    recorder = _Recorder()
    await _run(recorder, _experiment(0), _cases("inject-role-change", "off-topic-weather"))
    assert not [line for line in recorder.log if line.startswith("wait")]


async def test_a_skipped_run_neither_waits_nor_is_waited_for() -> None:
    # A skipped run makes no call, so waiting for it would only slow the run down.
    recorder = _Recorder(skip={("off-topic-weather", "single-pass")})
    await _run(recorder, _experiment(8), _cases("inject-role-change", "off-topic-weather"))
    assert recorder.log == [
        "run inject-role-change:single-pass",
        "wait 8",
        "run inject-role-change:decision-first",
        "run off-topic-weather:single-pass",
        "wait 8",
        "run off-topic-weather:decision-first",
    ]


async def test_a_run_that_made_no_call_is_not_waited_for() -> None:
    recorder = _Recorder(no_calls=True)
    await _run(recorder, _experiment(8), _cases("inject-role-change"))
    assert not [line for line in recorder.log if line.startswith("wait")]


async def test_progress_names_the_run_in_progress_while_waiting() -> None:
    # If the run stops during a wait, the result file names the run that was next.
    recorder = _Recorder()
    progress = comparison.Progress()
    seen: list[str | None] = []

    async def sleep(seconds: float) -> None:
        seen.append(progress.current)

    await comparison.run_paced(
        _experiment(8),
        _cases("inject-role-change"),
        progress,
        run_one=recorder.run_one,
        skip_reason=recorder.skip_reason,
        sleep=sleep,
    )
    assert seen == ["inject-role-change:decision-first"]


def _result(usage: dict[str, Any]) -> dict[str, Any]:
    return {
        "cases": [],
        "note": None,
        "arms": {
            "decision-first": {
                "cases": 2,
                "skipped": 0,
                "passed": 2,
                "checks": {},
                "judge": {"response_behavior_match": "pending"},
                "usage": {
                    "llm_calls": 7,
                    "estimated_cost_usd": None,
                    "usage_incomplete": True,
                    **usage,
                },
            }
        },
    }


def test_the_printed_summary_names_retries_and_rate_limits() -> None:
    out = io.StringIO()
    comparison.print_summary(
        _result({"retry_attempts": 3, "retried_calls": 2, "rate_limited_attempts": 2}), out
    )
    assert "retries: 3 attempt(s) in 2 call(s); 2 rate-limited attempt(s)" in out.getvalue()


@pytest.mark.parametrize("pace", [0, 8])
def test_the_result_records_the_pace(pace: float) -> None:
    # The experiment block of the result file carries every experiment field.
    assert _experiment(pace).model_dump(mode="json")["pace_seconds"] == pace
