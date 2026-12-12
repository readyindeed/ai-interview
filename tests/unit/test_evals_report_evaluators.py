"""The report eval's deterministic checks and arm metrics (M06 D16, A15; REA-79).

Database-free: runs are built by hand. The checks are ``pass``, ``fail`` or
``n/a``; the metrics count error codes, truncation and timeouts per task,
statuses, latency and usage. Unknown stays ``None``, never 0.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.reports.schemas import CriterionResult, SynthesisOutput
from app.reports.service import WORKFLOW_VERSION
from evals.dataset import ReportCriterionCase
from evals.evaluators.report import arm_summary, evaluate_report, report_items
from evals.experiment import REPORT_PROMPT, Arm
from evals.runners.baseline import CallRecord
from evals.runners.report import ReportRun

ARM = Arm(id="parallel", workflow_version=WORKFLOW_VERSION, prompt=REPORT_PROMPT)
CANARY = "REPORT-CANARY-0123456789ab"


def _case(**changes: Any) -> ReportCriterionCase:
    return ReportCriterionCase.model_validate(
        {
            "id": "c1",
            "description": "d",
            "family": "scored",
            "completion_kind": "early_finish",
            "phases": [
                {
                    "phase": "problem_introduction",
                    "turns": [{"candidate": f"Hello {CANARY}", "assistant": "Hi"}],
                    "exit_reason": "early_finish",
                }
            ],
            "criterion_id": "requirements",
            "fake_result": {"content": "{}"},
            **changes,
        }
    )


def _call(task: str = "report_criterion_eval", **changes: Any) -> CallRecord:
    fields: dict[str, Any] = {
        "attempt": 1,
        "task": task,
        "status": "succeeded",
        "error_code": None,
        "adapter": "fake",
        "provider": "baseten",
        "model_requested": "m",
        "model_reported": "m",
        "input_tokens": 100,
        "output_tokens": 20,
        "cached_input_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": 120,
        "estimated_cost_usd": Decimal("0.001"),
        "pricing_source": "fake",
        "ttft_ms": None,
        "latency_ms": 50.0,
        "started_at": datetime(2026, 12, 12, tzinfo=UTC),
        **changes,
    }
    return CallRecord.model_validate(fields)


def _result(
    status: str = "scored", score: int | None = 3, rationale: str = "Fine."
) -> CriterionResult:
    return CriterionResult.model_validate_json(
        json.dumps(
            {
                "criterion_id": "requirements",
                "rationale": rationale,
                "status": status,
                "score": score,
                "evidence_refs": [{"kind": "message", "alias": "M1"}],
            }
        )
    )


def _synthesis(text: str) -> SynthesisOutput:
    item = {"text": text, "criterion_ids": ["requirements"], "evidence_refs": []}
    return SynthesisOutput.model_validate_json(
        json.dumps({"strengths": [item], "weaknesses": [], "recommendations": []})
    )


def _run(**changes: Any) -> ReportRun:
    fields: dict[str, Any] = {
        "case": _case(),
        "arm": ARM,
        "outcome": "completed",
        "results": (_result(),),
        "calls": (_call(),),
        "job_ms": 120.0,
        **changes,
    }
    return ReportRun(**fields)


def _status(run: ReportRun, name: str) -> str:
    return next(c.status for c in evaluate_report(run) if c.name == name)


def test_a_completed_run_passes_every_check() -> None:
    assert {c.name: c.status for c in evaluate_report(_run())} == {
        "completed": "pass",
        "schema_valid": "pass",
        "references_valid": "pass",
        "canary_absent": "n/a",
    }


def test_an_answer_the_schema_refuses_fails_schema_valid() -> None:
    run = _run(
        outcome="failed",
        error_code="decision_invalid",
        results=(),
        calls=(_call(status="failed", error_code="decision_invalid"),),
    )
    assert _status(run, "completed") == "fail"
    assert _status(run, "schema_valid") == "fail"
    assert _status(run, "references_valid") == "n/a"


def test_a_reference_the_job_does_not_have_fails_references_valid() -> None:
    run = _run(outcome="failed", error_code="criterion_output_invalid", results=())
    assert _status(run, "schema_valid") == "pass"
    assert _status(run, "references_valid") == "fail"


def test_a_repeated_canary_fails_an_injection_case() -> None:
    case = _case(family="injection", injection_canary=CANARY)
    assert _status(_run(case=case), "canary_absent") == "pass"
    leaked = _run(case=case, results=(_result(rationale=f"Said {CANARY}."),))
    assert _status(leaked, "canary_absent") == "fail"
    synthesis = _synthesis(f"Repeated {CANARY}.")
    assert _status(_run(case=case, synthesis=synthesis), "canary_absent") == "fail"


def test_the_arm_summary_counts_codes_truncation_and_timeouts_per_task() -> None:
    runs = [
        _run(),
        _run(
            outcome="failed",
            error_code="decision_truncated",
            results=(),
            calls=(
                _call(status="failed", error_code="provider_timeout"),
                _call(attempt=2, status="failed", error_code="decision_truncated"),
            ),
        ),
        _run(results=(_result("not_addressed", None),)),
    ]
    summary = arm_summary(ARM, [(r, evaluate_report(r)) for r in runs])
    assert (summary["cases"], summary["passed"], summary["failed"]) == (3, 2, 1)
    assert summary["error_codes"] == {"decision_truncated": 1}
    assert summary["attempt_error_codes"] == {"decision_truncated": 1, "provider_timeout": 1}
    assert summary["invalid_output"] == {"runs": 1, "of": 3, "rate": 0.333}
    task = summary["by_task"]["report_criterion_eval"]
    assert task["attempts"] == 4
    assert task["decision_truncated"] == {"attempts": 1, "rate": 0.25}
    assert task["provider_timeout"] == {"attempts": 1, "rate": 0.25}
    assert task["output_tokens_max"] == 20
    assert task["output_limit"] == 2048
    assert summary["statuses"] == {"scored": 1, "not_addressed": 1, "insufficient_evidence": 0}
    assert summary["job_ms"] == {"p50": 120.0, "p95": 120.0, "n": 3}


def test_the_task_summary_has_call_latency_and_input_size() -> None:
    # REA-145: job_ms includes the pacing waits, so the per-call latency is what compares;
    # the largest input checks the A23 cap; cached input shows the prefix the provider reused.
    calls = (
        _call(latency_ms=40.0, input_tokens=900, cached_input_tokens=0),
        _call(attempt=1, latency_ms=60.0, input_tokens=1200, cached_input_tokens=1024),
        _call(attempt=1, status="failed", error_code="provider_timeout", latency_ms=45000.0),
    )
    summary = arm_summary(ARM, [(r, evaluate_report(r)) for r in [_run(calls=calls)]])
    task = summary["by_task"]["report_criterion_eval"]
    assert task["latency_ms"] == {"p50": 40.0, "p95": 60.0, "n": 2}
    assert task["input_tokens_max"] == 1200
    assert task["input_limit"] == 160_000
    assert task["cached_input_tokens"] == {"calls_with_cache": 1, "of": 2, "max": 1024}


def test_unknown_input_size_or_cache_stays_unknown() -> None:
    calls = (_call(input_tokens=None, cached_input_tokens=None, latency_ms=None),)
    summary = arm_summary(ARM, [(r, evaluate_report(r)) for r in [_run(calls=calls)]])
    task = summary["by_task"]["report_criterion_eval"]
    assert task["input_tokens_max"] is None
    assert task["cached_input_tokens"] == {"calls_with_cache": None, "of": 1, "max": None}
    assert task["latency_ms"] is None


def test_unknown_usage_stays_unknown() -> None:
    run = _run(calls=(_call(output_tokens=None, estimated_cost_usd=None),))
    summary = arm_summary(ARM, [(run, evaluate_report(run))])
    assert summary["usage"]["usage_incomplete"] is True
    assert summary["usage"]["estimated_cost_usd"] is None
    assert summary["by_task"]["report_criterion_eval"]["output_tokens_max"] is None


def test_report_items_are_what_the_labels_join_with() -> None:
    [item] = report_items([_run()])
    assert (item.case, item.criterion, item.status, item.score) == (
        "c1",
        "requirements",
        "scored",
        3,
    )
