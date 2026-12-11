"""Contracts and errors of the AI boundary (M01 D9, D10, D11)."""

import copy
import pickle
from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from app.llm.contracts import (
    ChatMessage,
    Correlation,
    LlmRequest,
    LlmStreamEvent,
    ModelConfig,
    PromptRef,
    StreamEnd,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import ERROR_TABLE, AdapterError, LlmError, ProviderMismatchError

PROMPT = PromptRef(prompt_id="baseline/interviewer", prompt_version="1", prompt_sha256="0" * 64)


def _request(**overrides: object) -> LlmRequest:
    fields: dict[str, object] = {
        "provider": "openai",
        "model": "gpt-5.4-mini",
        "messages": [ChatMessage(role="user", content="hello")],
        "task": "baseline_response",
        "profile": "balanced",
        "max_output_tokens": 1024,
        "prompt_ref": PROMPT,
    }
    fields.update(overrides)
    return LlmRequest(**fields)  # type: ignore[arg-type]


def test_request_has_the_d9_fields_and_defaults() -> None:
    request = _request()
    assert request.correlation == Correlation()
    assert request.prompt_ref.prompt_id == "baseline/interviewer"


@pytest.mark.parametrize("digest", [None, "", "0" * 63, "g" * 64, "A" * 64])
def test_a_prompt_ref_needs_a_full_lowercase_sha256(digest: str | None) -> None:
    """M03 D2 (REA-18): every call names the exact bytes of its template."""
    fields = {"prompt_id": "decision", "prompt_version": "decision@2"}
    if digest is not None:
        fields["prompt_sha256"] = digest
    with pytest.raises(ValidationError):
        PromptRef(**fields)


def test_request_is_frozen() -> None:
    request = _request()
    with pytest.raises(ValidationError):
        request.provider = "baseten"  # type: ignore[misc]


@pytest.mark.parametrize(
    "overrides",
    [
        {"provider": ""},
        {"model": ""},
        {"messages": []},
        {"task": "unknown_task"},
        {"profile": "turbo"},
        {"max_output_tokens": 0},
        {"unexpected": 1},
    ],
)
def test_request_rejects_invalid_fields(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _request(**overrides)


def test_correlation_carries_ids() -> None:
    session, turn = uuid4(), uuid4()
    correlation = Correlation(session_id=session, turn_id=turn, request_id="req-1")
    assert _request(correlation=correlation).correlation.session_id == session


def test_model_config_has_one_model_per_profile() -> None:
    config = ModelConfig.single("gpt-5.4-mini")
    assert {config.model_for(p) for p in ("fast", "balanced", "quality")} == {"gpt-5.4-mini"}


def test_stream_events_are_a_discriminated_union() -> None:
    adapter: TypeAdapter[LlmStreamEvent] = TypeAdapter(LlmStreamEvent)
    events = [
        TextDelta(text="Hi"),
        UsageReport(usage=Usage(input_tokens=3, output_tokens=1, total_tokens=4)),
        StreamEnd(finish_reason="stop", model_reported="gpt-5.4-mini-2026-03-17"),
    ]
    for event in events:
        assert adapter.validate_python(event.model_dump()) == event


def test_usage_fields_are_unknown_by_default_not_zero() -> None:
    usage = Usage()
    assert usage.input_tokens is None and usage.output_tokens is None


def test_text_delta_is_never_empty() -> None:
    with pytest.raises(ValidationError):
        TextDelta(text="")


# --- Errors (D10) -----------------------------------------------------------


def test_every_d10_code_has_retryable_and_user_action() -> None:
    assert ERROR_TABLE["provider_key_missing"] == (False, "configure_key")
    assert ERROR_TABLE["provider_rate_limited"] == (True, "wait_and_retry")
    assert ERROR_TABLE["stream_interrupted"] == (True, "retry")
    assert ERROR_TABLE["decision_invalid"] == (True, "retry")  # M02 D9
    assert ERROR_TABLE["model_capability_missing"] == (False, "none")  # M02 D9
    # REA-122: why a structured decision or a streamed reply ended early.
    assert ERROR_TABLE["decision_truncated"] == (True, "retry")
    assert ERROR_TABLE["decision_refused"] == (False, "edit_input")
    assert ERROR_TABLE["response_truncated"] == (True, "retry")
    # M03 D14 (REA-18): context assembly and phase summaries.
    assert ERROR_TABLE["context_budget_exceeded"] == (False, "none")
    assert ERROR_TABLE["context_window_unknown"] == (False, "none")
    assert ERROR_TABLE["phase_summary_failed"] == (True, "retry")
    assert ERROR_TABLE["phase_summary_invalid"] == (True, "retry")
    assert ERROR_TABLE["agent_loop_aborted"] == (True, "retry")
    # REA-143: tool results of a later decision step do not fit; a retry starts afresh.
    assert ERROR_TABLE["tool_context_exceeded"] == (True, "retry")
    assert len(ERROR_TABLE) == 24


def test_error_takes_retryable_and_user_action_from_the_table() -> None:
    error = LlmError("quota", code="provider_quota_exhausted")
    assert (error.retryable, error.user_action, error.transient) == (
        False,
        "check_provider_account",
        False,
    )


def test_unknown_code_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown"):
        LlmError("x", code="nope")  # type: ignore[arg-type]


def test_retry_after_needs_a_transient_error() -> None:
    with pytest.raises(ValueError, match="transient"):
        LlmError("x", code="provider_auth_failed", retry_after=2.0)


def test_provider_mismatch_names_both_providers_and_no_content() -> None:
    error = ProviderMismatchError(expected="openai", actual="baseten")
    assert "openai" in str(error) and "baseten" in str(error)
    assert error.code == "internal_error"
    assert error.retryable is False


@pytest.mark.parametrize(
    "error",
    [
        AdapterError("rate limited", code="provider_rate_limited", transient=True, retry_after=3),
        ProviderMismatchError(expected="openai", actual="baseten"),
    ],
)
def test_errors_survive_copy_and_pickle(error: LlmError) -> None:
    for clone in (copy.deepcopy(error), pickle.loads(pickle.dumps(error))):  # noqa: S301
        assert type(clone) is type(error)
        assert (clone.code, clone.transient, clone.retry_after, str(clone)) == (
            error.code,
            error.transient,
            error.retry_after,
            str(error),
        )
