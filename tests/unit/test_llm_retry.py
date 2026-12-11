"""The gateway's retry policy (M01 D10): 2 retries, full jitter, caps."""

import pytest

from app.llm.errors import LlmError
from app.llm.profiles import TASK_PROFILES, profile_for
from app.llm.retry import RetryPolicy

POLICY = RetryPolicy()
TRANSIENT = LlmError("busy", code="provider_unavailable", transient=True)


def _always(value: float) -> float:
    return value


def test_defaults_are_the_d10_numbers() -> None:
    assert (
        RetryPolicy(
            max_retries=2,
            base_seconds=1.0,
            factor=2.0,
            cap_seconds=8.0,
            retry_after_cap_seconds=20.0,
            total_seconds=30.0,
        )
        == POLICY
    )


@pytest.mark.parametrize(("retry_number", "ceiling"), [(1, 1.0), (2, 2.0)])
def test_full_jitter_draws_between_zero_and_the_ceiling(retry_number: int, ceiling: float) -> None:
    assert POLICY.next_delay(retry_number, TRANSIENT, elapsed=0, rand=lambda: 1.0) == ceiling
    assert POLICY.next_delay(retry_number, TRANSIENT, elapsed=0, rand=lambda: 0.25) == ceiling / 4


def test_the_backoff_ceiling_is_capped_at_eight_seconds() -> None:
    policy = RetryPolicy(max_retries=10)
    assert policy.next_delay(6, TRANSIENT, elapsed=0, rand=lambda: 1.0) == 8.0


def test_at_most_two_retries() -> None:
    assert POLICY.next_delay(3, TRANSIENT, elapsed=0, rand=lambda: 0.5) is None


def test_retry_after_is_honoured() -> None:
    error = LlmError("slow down", code="provider_rate_limited", transient=True, retry_after=5)
    assert POLICY.next_delay(1, error, elapsed=0, rand=lambda: 0.0) == 5


def test_retry_after_is_capped_at_twenty_seconds() -> None:
    error = LlmError("slow down", code="provider_rate_limited", transient=True, retry_after=90)
    assert POLICY.next_delay(1, error, elapsed=0, rand=lambda: 0.0) == 20


def test_no_retry_that_would_end_after_thirty_seconds() -> None:
    error = LlmError("slow down", code="provider_rate_limited", transient=True, retry_after=20)
    assert POLICY.next_delay(2, error, elapsed=10.0, rand=lambda: 0.0) == 20
    assert POLICY.next_delay(2, error, elapsed=10.5, rand=lambda: 0.0) is None


@pytest.mark.parametrize(
    "error",
    [
        LlmError("quota", code="provider_quota_exhausted"),
        LlmError("auth", code="provider_auth_failed"),
        LlmError("cut", code="stream_interrupted"),
    ],
)
def test_errors_that_are_not_transient_are_never_retried(error: LlmError) -> None:
    assert POLICY.next_delay(1, error, elapsed=0, rand=lambda: 0.5) is None


def test_task_profiles() -> None:
    # M02 D8: the decision runs on Fast, the response on Balanced.
    assert TASK_PROFILES == {
        "baseline_response": "balanced",
        "decision": "fast",
        "response": "balanced",
        "judge": "quality",
        # M03 A9: the phase summary is a small, fast structured call.
        "summary": "fast",
        # M06 A7: every report call.
        "report_criterion_eval": "quality",
        "report_single_pass_eval": "quality",
        "report_synthesis": "quality",
    }
    assert profile_for("baseline_response") == "balanced"
    assert profile_for("decision") == "fast"
    assert profile_for("response") == "balanced"
    assert profile_for("summary") == "fast"
