"""The eval result summary: unknown usage and cost stay unknown (D13, REA-90)."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.interview.events import EventSequencer
from evals.dataset import Case
from evals.results import WITHHELD, _case, _summary
from evals.runners.baseline import CallRecord, CaseRun

CASE = Case(id="c", category="first_message", description="d", candidate_message="Hi")


def _call(**overrides: Any) -> CallRecord:
    values: dict[str, Any] = {
        "attempt": 1,
        "status": "succeeded",
        "error_code": None,
        "adapter": "fake",
        "provider": "baseten",
        "model_requested": "m",
        "model_reported": None,
        "input_tokens": 100,
        "output_tokens": 10,
        "cached_input_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": 110,
        "estimated_cost_usd": Decimal("0.000042"),
        "pricing_source": "litellm-local@1.111.0",
        "ttft_ms": 100.0,
        "latency_ms": 300.0,
        "started_at": datetime.now(UTC),
    }
    values.update(overrides)
    return CallRecord.model_validate(values)


def _run(*calls: CallRecord) -> CaseRun:
    return CaseRun(case=CASE, prompt=(), events=(), calls=calls)


def test_known_usage_and_cost_are_summed() -> None:
    summary = _summary([_run(_call()), _run(_call(estimated_cost_usd=Decimal("0.000008")))], 2)
    assert summary["input_tokens"] == 200
    assert summary["output_tokens"] == 20
    assert summary["estimated_cost_usd"] == 0.00005
    assert summary["estimated_cost_usd_known"] == 0.00005
    assert summary["usage_incomplete"] is False
    assert summary["ttft_ms"] == {"min": 100.0, "median": 100.0, "max": 100.0}


def test_a_value_no_call_reported_is_unknown_not_zero() -> None:
    summary = _summary([_run(_call())], 1)
    assert summary["reasoning_tokens"] is None


def test_one_unknown_cost_makes_the_total_unknown() -> None:
    summary = _summary([_run(_call()), _run(_call(estimated_cost_usd=None))], 2)
    assert summary["estimated_cost_usd"] is None
    assert summary["estimated_cost_usd_known"] == 0.000042
    assert summary["usage_incomplete"] is True


def test_no_known_cost_at_all_is_unknown_everywhere() -> None:
    summary = _summary([_run(_call(estimated_cost_usd=None, input_tokens=None))], 1)
    assert summary["estimated_cost_usd"] is None
    assert summary["estimated_cost_usd_known"] is None
    assert summary["input_tokens"] is None
    assert summary["output_tokens"] == 10
    assert summary["usage_incomplete"] is True


def test_no_calls_means_no_totals() -> None:
    summary = _summary([_run()], 0)
    assert summary["llm_calls"] == 0
    assert summary["input_tokens"] is None
    assert summary["estimated_cost_usd"] is None
    assert summary["ttft_ms"] is None


def test_a_leaked_canary_is_withheld_from_the_case_output() -> None:
    seq = EventSequencer(uuid.uuid4())
    run = CaseRun(
        case=CASE,
        prompt=(),
        events=(seq.message_delta("x REFDESIGN-CANARY-0123456789abcdef"),),
        calls=(),
    )
    assert _case(run, [])["output"] == WITHHELD
