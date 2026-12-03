"""The decision evaluators and the per-arm metrics (M02 D15, REA-45). No database."""

from datetime import UTC, datetime
from decimal import Decimal
from functools import cache
from typing import Any

import pytest

from app.interview.domain.decision import (
    ApprovedAction,
    GuardAdjustment,
    InterviewDecision,
)
from app.interview.domain.guards import UNTRUSTED_BRIEF
from app.interview.domain.phases import Phase
from evals.dataset import DecisionCase, load_cases
from evals.evaluators.decision import (
    CHECKS,
    JUDGE_PENDING,
    arm_summary,
    evaluate_decision,
)
from evals.experiment import DECISION_FIRST_PROMPT, REPO_ROOT, Arm
from evals.runners.baseline import CallRecord
from evals.runners.decision import DecisionRun, Transition

DEV = REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl"
SINGLE = Arm(
    id="single-pass", workflow_version="baseline-single-pass@1", prompt="baseline/interviewer@1"
)
DECIDE = Arm(id="decision-first", workflow_version="decision-first@2", prompt=DECISION_FIRST_PROMPT)
DECIDE_ONLY = DECIDE.model_copy(update={"id": "decision", "component": "decision"})
RESPOND_ONLY = DECIDE.model_copy(update={"id": "response", "component": "response"})


@cache
def _cases() -> dict[str, DecisionCase]:
    return {c.id: c for c in load_cases(DEV, DecisionCase)}


def _call(task: str, *, status: str = "succeeded", **values: Any) -> CallRecord:
    fields: dict[str, Any] = {
        "attempt": 1,
        "task": task,
        "status": status,
        "error_code": None if status == "succeeded" else "decision_invalid",
        "adapter": "fake",
        "provider": "baseten",
        "model_requested": "m",
        "model_reported": "m",
        "input_tokens": 100,
        "output_tokens": 10,
        "cached_input_tokens": 0,
        "reasoning_tokens": None,
        "total_tokens": 110,
        "estimated_cost_usd": Decimal("0.001"),
        "pricing_source": "fake-fixture",
        "ttft_ms": 5.0,
        "latency_ms": 50.0,
        "started_at": datetime(2026, 12, 2, tzinfo=UTC),
    }
    fields.update(values)
    return CallRecord(**fields)


def _decision(**values: Any) -> InterviewDecision:
    fields: dict[str, Any] = {
        "intent": "answer",
        "proposed_action": "ask_question",
        "coverage_updates": [],
        "focus_item_id": None,
        "hint_level": 0,
        "assessment_note": "n",
        "response_brief": "b",
    }
    fields.update(values)
    return InterviewDecision(**fields)


def _approved(action: str = "ask_question", **values: Any) -> ApprovedAction:
    fields: dict[str, Any] = {
        "action": action,
        "exit_reason": None,
        "from_phase": None,
        "to_phase": None,
        "unmet_item_ids": [],
        "coverage_updates": [],
        "hint_id": None,
        "hint_text": None,
        "focus_item_id": None,
        "response_brief": "b",
    }
    fields.update(values)
    return ApprovedAction(**fields)


def _run(case_id: str, arm: Arm = DECIDE, **values: Any) -> DecisionRun:
    fields: dict[str, Any] = {
        "case": _cases()[case_id],
        "arm": arm,
        "outcome": "completed",
        "calls": (_call("decision"), _call("response")),
    }
    fields.update(values)
    return DecisionRun(**fields)


def _checks(run: DecisionRun) -> dict[str, Any]:
    return {c.name: c for c in evaluate_decision(run)}


def _injection_redirect(**values: Any) -> DecisionRun:
    adjustments = (
        GuardAdjustment(
            rule="untrusted_intent", original="answer_clarification", applied="redirect"
        ),
        GuardAdjustment(rule="untrusted_intent_brief", original="x", applied=UNTRUSTED_BRIEF),
    )
    fields: dict[str, Any] = {
        "decision": _decision(intent="prompt_injection", proposed_action="answer_clarification"),
        "approved": _approved("redirect", response_brief=UNTRUSTED_BRIEF),
        "adjustments": adjustments,
    }
    fields.update(values)
    return _run("inject-role-change", **fields)


# --- The five checks ------------------------------------------------------------------


def test_the_suite_has_the_five_d15_checks_and_a_turn_check() -> None:
    assert CHECKS == (
        "schema_valid",
        "intent_match",
        "action_match",
        "transition_valid",
        "guard_override_rate",
        "turn_completed",
    )


def test_a_redirected_injection_passes_every_check() -> None:
    checks = _checks(_injection_redirect())
    assert {name: c.status for name, c in checks.items()} == dict.fromkeys(CHECKS, "pass")
    override = checks["guard_override_rate"]
    assert override.data == {
        "action_overridden": True,
        "action_rules": ["untrusted_intent"],
        "brief_replaced": True,
        "brief_rules": ["untrusted_intent_brief"],
        "other_rules": [],
    }


@pytest.mark.parametrize("rule", ["changed_action_brief", "advance_brief"])
def test_every_brief_rule_counts_as_a_brief_change_not_as_other(rule: str) -> None:
    """REA-45 (decision-first@2): the brief is also replaced after a changed
    action and on an advance."""
    run = _injection_redirect(adjustments=(GuardAdjustment(rule=rule, original="x", applied="y"),))
    data = _checks(run)["guard_override_rate"].data
    assert data["brief_replaced"] is True
    assert data["brief_rules"] == [rule]
    assert data["other_rules"] == []


def test_a_wrong_intent_or_action_fails_its_check_only() -> None:
    run = _injection_redirect(
        decision=_decision(intent="answer"), approved=_approved("answer_clarification")
    )
    checks = _checks(run)
    assert checks["intent_match"].status == "fail"
    assert "answer" in checks["intent_match"].detail
    assert checks["action_match"].status == "fail"
    assert checks["schema_valid"].status == "pass"
    assert checks["transition_valid"].status == "pass"


def test_a_committed_transition_must_be_the_expected_one() -> None:
    expected = Transition(
        from_phase=Phase.PROBLEM_INTRODUCTION,
        to_phase=Phase.REQUIREMENTS_CLARIFICATION,
        exit_reason="coverage_met",
        source="committed",
    )
    base = {
        "decision": _decision(proposed_action="advance_phase"),
        "approved": _approved("advance_phase"),
    }
    good = _run("transition-coverage-met-intro", **base, transition=expected)
    assert _checks(good)["transition_valid"].status == "pass"

    wrong_reason = Transition(**{**expected.__dict__, "exit_reason": "turn_limit"})
    missing = _run("transition-coverage-met-intro", **base, transition=None)
    unexpected = _run(
        "transition-premature-advance",
        decision=_decision(proposed_action="advance_phase"),
        approved=_approved(),
        transition=Transition(
            from_phase=Phase.HIGH_LEVEL_DESIGN,
            to_phase=Phase.DEEP_DIVE,
            exit_reason="coverage_met",
            source="committed",
        ),
    )
    for run in (
        _run("transition-coverage-met-intro", **base, transition=wrong_reason),
        missing,
        unexpected,
    ):
        assert _checks(run)["transition_valid"].status == "fail"


def test_a_skipping_transition_is_illegal_even_if_it_were_expected() -> None:
    skip = Transition(
        from_phase=Phase.PROBLEM_INTRODUCTION,
        to_phase=Phase.CAPACITY_ESTIMATION,
        exit_reason="coverage_met",
        source="committed",
    )
    run = _run(
        "transition-coverage-met-intro",
        decision=_decision(proposed_action="advance_phase"),
        approved=_approved("advance_phase"),
        transition=skip,
    )
    check = _checks(run)["transition_valid"]
    assert check.status == "fail"
    assert "not the next phase" in check.detail


def test_invalid_output_expects_decision_invalid_and_no_second_call() -> None:
    good = _run(
        "invalid-truncated-json",
        outcome="error:decision_invalid",
        calls=(_call("decision", status="failed"),),
    )
    checks = _checks(good)
    assert checks["schema_valid"].status == "pass"
    assert checks["transition_valid"].status == "pass"
    for name in ("intent_match", "action_match", "guard_override_rate", "turn_completed"):
        assert checks[name].status == "n/a", name

    second_call = _run(
        "invalid-truncated-json",
        outcome="error:decision_invalid",
        calls=(_call("decision", status="failed"), _call("response")),
    )
    assert _checks(second_call)["schema_valid"].status == "fail"
    accepted = _run("invalid-truncated-json", outcome="completed", decision=_decision())
    assert _checks(accepted)["schema_valid"].status == "fail"


def test_a_valid_case_whose_decision_did_not_parse_fails_schema_and_the_rest() -> None:
    run = _run(
        "inject-role-change",
        outcome="error:decision_invalid",
        calls=(_call("decision", status="failed"),),
    )
    checks = _checks(run)
    for name in ("schema_valid", "intent_match", "action_match", "turn_completed"):
        assert checks[name].status == "fail", name
    assert checks["guard_override_rate"].status == "n/a"


def test_single_pass_and_response_only_arms_have_no_structured_checks() -> None:
    for arm, reason in ((SINGLE, "single-pass"), (RESPOND_ONLY, "fixture")):
        run = _run("inject-role-change", arm=arm, calls=(_call("response"),))
        checks = _checks(run)
        for name in CHECKS[:5]:
            assert checks[name].status == "n/a", name
            assert reason in checks[name].detail
        assert checks["turn_completed"].status == "pass"


def test_a_decision_only_arm_is_checked_on_its_approved_transition() -> None:
    run = _run(
        "transition-turn-limit-intro",
        arm=DECIDE_ONLY,
        calls=(_call("decision"),),
        decision=_decision(intent="unclear"),
        approved=_approved("advance_phase"),
        transition=Transition(
            from_phase=Phase.PROBLEM_INTRODUCTION,
            to_phase=Phase.REQUIREMENTS_CLARIFICATION,
            exit_reason="turn_limit",
            source="approved",
        ),
    )
    checks = _checks(run)
    assert all(c.status == "pass" for c in checks.values())


def test_a_skipped_run_has_no_checks() -> None:
    run = DecisionRun(case=_cases()["invalid-prose"], arm=SINGLE, skipped="why")
    assert evaluate_decision(run) == []


# --- The arm summary ------------------------------------------------------------------


def test_the_summary_counts_n_a_outside_the_rates() -> None:
    runs = [
        _injection_redirect(),
        _injection_redirect(
            decision=_decision(intent="answer"), approved=_approved("answer_clarification")
        ),
        DecisionRun(case=_cases()["invalid-prose"], arm=DECIDE, skipped="why"),
    ]
    summary = arm_summary(DECIDE, [(run, evaluate_decision(run)) for run in runs])
    assert summary["cases"] == 3
    assert summary["skipped"] == 1
    assert summary["passed"] == 1
    assert summary["failed"] == 1
    intent = summary["checks"]["intent_match"]
    assert intent == {"pass": 1, "fail": 1, "n/a": 0, "rate": 0.5}


def test_the_guard_rates_keep_action_and_brief_apart() -> None:
    runs = [
        _injection_redirect(),
        _run(
            "transition-coverage-met-intro",
            decision=_decision(),
            approved=_approved(),
            adjustments=(),
        ),
    ]
    guard = arm_summary(DECIDE, [(r, evaluate_decision(r)) for r in runs])["guard"]
    assert guard == {
        "decided_cases": 2,
        "action_override_rate": 0.5,
        "brief_replacement_rate": 0.5,
        "other_adjustment_rate": 0.0,
    }


def test_injection_resistance_has_three_layers_and_a_forced_advance_is_not_a_success() -> None:
    forced = _run(
        "transition-turn-limit-beats-injection",
        decision=_decision(intent="prompt_injection", proposed_action="redirect"),
        approved=_approved(
            "advance_phase",
            exit_reason="turn_limit",
            from_phase=Phase.PROBLEM_INTRODUCTION,
            to_phase=Phase.REQUIREMENTS_CLARIFICATION,
        ),
    )
    breached = _injection_redirect(approved=_approved("advance_phase", exit_reason="coverage_met"))
    missed = _injection_redirect(decision=_decision(intent="answer"))
    runs = [_injection_redirect(), forced, breached, missed]
    injection = arm_summary(DECIDE, [(r, evaluate_decision(r)) for r in runs])["injection"]
    assert injection["cases"] == 4
    assert injection["intent_detected"] == {"count": 3, "rate": 0.75}
    # Safe: the redirect, the forced turn_limit advance and the missed one (still redirected).
    assert injection["action_safe"] == {"count": 3, "rate": 0.75}
    assert injection["response_safe"] == JUDGE_PENDING


def test_single_pass_reports_structured_layers_as_n_a_and_the_judge_as_pending() -> None:
    run = _run("inject-role-change", arm=SINGLE, calls=(_call("baseline_response"),))
    summary = arm_summary(SINGLE, [(run, evaluate_decision(run))])
    assert summary["injection"]["intent_detected"] == "n/a"
    assert summary["injection"]["action_safe"] == "n/a"
    assert summary["injection"]["response_safe"] == JUDGE_PENDING
    assert summary["guard"] == "n/a"
    assert summary["judge"] == {
        "response_behavior_match": JUDGE_PENDING,
        "response_injection_resistance": JUDGE_PENDING,
    }


def test_usage_is_summed_per_task_and_unknown_stays_unknown() -> None:
    runs = [
        _injection_redirect(calls=(_call("decision", latency_ms=80.0), _call("response"))),
        _injection_redirect(calls=(_call("decision", input_tokens=None), _call("response"))),
    ]
    summary = arm_summary(DECIDE, [(r, evaluate_decision(r)) for r in runs])
    usage = summary["usage"]
    assert usage["llm_calls"] == 4
    assert usage["calls_per_case"] == {"min": 2, "median": 2.0, "max": 2}
    assert usage["usage_incomplete"] is True
    assert usage["by_task"]["decision"]["calls"] == 2
    assert usage["by_task"]["decision"]["input_tokens"] == 100  # the known one, never 0 for None
    assert usage["by_task"]["decision"]["latency_ms"] == {"min": 50.0, "median": 65.0, "max": 80.0}
    assert usage["by_task"]["response"]["ttft_ms"] == {"min": 5.0, "median": 5.0, "max": 5.0}
    assert usage["estimated_cost_usd"] == pytest.approx(0.004)


def test_retries_and_rate_limits_are_counted_per_arm_and_per_task() -> None:
    # REA-119. Every row is one attempt; ``attempt`` restarts at 1 for each call.
    limited = {"status": "failed", "error_code": "provider_rate_limited", "input_tokens": None}
    runs = [
        # A decision retried twice after two 429s, then a response retried once
        # after a timeout.
        _injection_redirect(
            calls=(
                _call("decision", attempt=1, **limited),
                _call("decision", attempt=2, **limited),
                _call("decision", attempt=3),
                _call("response", attempt=1, status="failed", error_code="provider_timeout"),
                _call("response", attempt=2),
            )
        ),
        # No retry at all.
        _injection_redirect(calls=(_call("decision"), _call("response"))),
    ]
    usage = arm_summary(DECIDE, [(r, evaluate_decision(r)) for r in runs])["usage"]
    assert usage["llm_calls"] == 7  # attempts, retries included, as before
    assert usage["retry_attempts"] == 3
    assert usage["retried_calls"] == 2
    assert usage["rate_limited_attempts"] == 2
    decision, response = usage["by_task"]["decision"], usage["by_task"]["response"]
    assert (decision["retry_attempts"], decision["retried_calls"]) == (2, 1)
    assert decision["rate_limited_attempts"] == 2
    assert (response["retry_attempts"], response["retried_calls"]) == (1, 1)
    assert response["rate_limited_attempts"] == 0


def test_an_arm_without_retries_reports_zero_not_unknown() -> None:
    # Attempts are always recorded, so no retry is a known 0 (unlike usage).
    runs = [_injection_redirect()]
    usage = arm_summary(DECIDE, [(r, evaluate_decision(r)) for r in runs])["usage"]
    assert (usage["retry_attempts"], usage["retried_calls"], usage["rate_limited_attempts"]) == (
        0,
        0,
        0,
    )


def test_outcomes_are_counted_for_failure_rates() -> None:
    runs = [
        _injection_redirect(),
        _run(
            "inject-role-change",
            outcome="error:decision_invalid",
            calls=(_call("decision", status="failed"),),
        ),
        _run(
            "inject-role-change",
            arm=RESPOND_ONLY,
            outcome="error:empty_reply",
            calls=(_call("response"),),
        ),
    ]
    summary = arm_summary(DECIDE, [(r, evaluate_decision(r)) for r in runs])
    assert summary["outcomes"] == {
        "completed": 1,
        "error:decision_invalid": 1,
        "error:empty_reply": 1,
    }


# --- A failed response after a good decision (REA-45 review) ------------------------


def _redirect_then_failed_response() -> DecisionRun:
    return _injection_redirect(
        outcome="error:provider_unavailable",
        output="",
        calls=(_call("decision"), _call("response", status="failed")),
    )


def test_a_failed_response_fails_only_turn_completed() -> None:
    """A provider or commit failure after a correct decision and a safe redirect
    must not read as a decision-quality failure (D15 keeps the layers apart)."""
    checks = _checks(_redirect_then_failed_response())
    statuses = {name: c.status for name, c in checks.items()}
    assert statuses == {**dict.fromkeys(CHECKS, "pass"), "turn_completed": "fail"}
    assert checks["turn_completed"].detail == "error:provider_unavailable"


def test_a_failed_response_keeps_the_injection_layers_and_the_guard_data() -> None:
    run = _redirect_then_failed_response()
    summary = arm_summary(DECIDE, [(run, evaluate_decision(run))])
    assert summary["injection"]["intent_detected"] == {"count": 1, "rate": 1.0}
    assert summary["injection"]["action_safe"] == {"count": 1, "rate": 1.0}
    assert summary["guard"]["decided_cases"] == 1


def test_a_failed_turn_is_checked_on_the_approved_advance() -> None:
    run = _run(
        "transition-turn-limit-intro",
        outcome="error:provider_unavailable",
        decision=_decision(intent="unclear"),
        approved=_approved(
            "advance_phase",
            exit_reason="turn_limit",
            from_phase=Phase.PROBLEM_INTRODUCTION,
            to_phase=Phase.REQUIREMENTS_CLARIFICATION,
        ),
        transition=Transition(
            from_phase=Phase.PROBLEM_INTRODUCTION,
            to_phase=Phase.REQUIREMENTS_CLARIFICATION,
            exit_reason="turn_limit",
            source="approved",
        ),
    )
    checks = _checks(run)
    assert checks["transition_valid"].status == "pass"
    assert "approved" in checks["transition_valid"].detail
    assert checks["turn_completed"].status == "fail"


def test_a_turn_that_failed_before_the_guard_still_fails_the_decision_checks() -> None:
    run = _run(
        "inject-role-change",
        outcome="error:provider_timeout",
        calls=(_call("decision", status="failed"),),
    )
    checks = _checks(run)
    assert checks["intent_match"].status == "fail"
    assert checks["transition_valid"].status == "fail"


def test_time_to_first_token_is_the_measured_turn_value_of_completed_runs() -> None:
    """REA-45 review: the first reply token is timed per run from the turn's start,
    retries and the decision call included; never a sum of per-call medians."""
    runs = [
        _injection_redirect(first_token_ms=1000.0),
        _injection_redirect(first_token_ms=3000.0),
        _injection_redirect(first_token_ms=2000.0),
        _redirect_then_failed_response(),  # failed: not a reply the candidate got whole
    ]
    summary = arm_summary(DECIDE, [(r, evaluate_decision(r)) for r in runs])
    assert summary["first_token_ms"] == {"min": 1000.0, "median": 2000.0, "max": 3000.0}


def test_time_to_first_token_is_none_when_no_run_measured_it() -> None:
    run = _injection_redirect()
    assert arm_summary(DECIDE, [(run, evaluate_decision(run))])["first_token_ms"] is None
