"""Typed turn events (M01 D8): envelope, sequencing and the D10 error mapping."""

import json
import uuid
from datetime import UTC, datetime
from typing import get_args

import pytest
from pydantic import TypeAdapter, ValidationError

from app.interview.domain.phases import Phase
from app.interview.domain.state import SessionStateView, build_state_view
from app.interview.events import (
    ERROR_MESSAGES,
    CallUsage,
    EventSequencer,
    TurnEvent,
    UsageTotals,
    error_data,
)
from app.llm.errors import ERROR_TABLE, ErrorCode
from tests.interview_domain_fixtures import snapshot

TURN_ID = uuid.uuid4()
SESSION_ID = uuid.uuid4()

# The D10 table, written out again on purpose: the test is the second source.
D10: dict[str, tuple[bool, str]] = {
    "provider_key_missing": (False, "configure_key"),
    "provider_auth_failed": (False, "configure_key"),
    "provider_permission_denied": (False, "check_provider_account"),
    "provider_quota_exhausted": (False, "check_provider_account"),
    "model_not_found": (False, "none"),
    "context_too_large": (False, "edit_input"),
    "content_policy": (False, "edit_input"),
    "provider_bad_request": (False, "none"),
    "provider_rate_limited": (True, "wait_and_retry"),
    "provider_unavailable": (True, "retry"),
    "provider_timeout": (True, "retry"),
    "stream_interrupted": (True, "retry"),
    "internal_error": (True, "retry"),
    # M02 D9 (REA-19).
    "decision_invalid": (True, "retry"),
    "model_capability_missing": (False, "none"),
    # REA-122: why a structured decision or a streamed reply failed.
    "decision_truncated": (True, "retry"),
    "decision_refused": (False, "edit_input"),
    "response_truncated": (True, "retry"),
    # M03 D14 (REA-18): context assembly and phase summaries.
    "context_budget_exceeded": (False, "none"),
    "context_window_unknown": (False, "none"),
    "phase_summary_failed": (True, "retry"),
    "phase_summary_invalid": (True, "retry"),
    # M05 D2, D6 (REA-80): the turn graph hit its recursion limit (a bug).
    "agent_loop_aborted": (True, "retry"),
    # REA-143: a later decision step's tool results do not fit the context.
    "tool_context_exceeded": (True, "retry"),
}


TOTALS = UsageTotals(
    input_tokens=10,
    output_tokens=3,
    cached_input_tokens=0,
    estimated_cost_usd=0.0,
    incomplete=True,
)


def _usage() -> CallUsage:
    return CallUsage(
        llm_call_id=uuid.uuid4(),
        input_tokens=10,
        output_tokens=3,
        cached_input_tokens=None,
        reasoning_tokens=None,
        estimated_cost_usd=None,
        ttft_ms=12.5,
        latency_ms=40.0,
    )


def test_sequencer_numbers_events_from_one_and_sets_the_envelope() -> None:
    seq = EventSequencer(TURN_ID)
    events = [
        seq.turn_started(session_id=SESSION_ID, attempt=1),
        seq.message_delta("Hello"),
        seq.usage_updated(_usage(), TOTALS),
    ]
    seq.mark_committed()
    events.append(seq.turn_completed(assistant_message_id=uuid.uuid4(), state_version=2))
    assert [e.seq for e in events] == [1, 2, 3, 4]
    assert [e.type for e in events] == [
        "turn_started",
        "message_delta",
        "usage_updated",
        "turn_completed",
    ]
    assert all(e.turn_id == TURN_ID for e in events)


def test_envelope_json_shape() -> None:
    event = EventSequencer(TURN_ID).turn_started(session_id=SESSION_ID, attempt=2)
    assert event.model_dump(mode="json") == {
        "type": "turn_started",
        "seq": 1,
        "turn_id": str(TURN_ID),
        "data": {"session_id": str(SESSION_ID), "attempt": 2},
    }


def test_usage_updated_carries_the_session_totals() -> None:
    event = EventSequencer(TURN_ID).usage_updated(_usage(), TOTALS)
    data = event.model_dump(mode="json")["data"]
    assert set(data) == {"call", "session_totals"}
    assert data["session_totals"] == {
        "input_tokens": 10,
        "output_tokens": 3,
        "cached_input_tokens": 0,
        "estimated_cost_usd": 0.0,
        "incomplete": True,
    }
    assert set(data["call"]) == {
        "llm_call_id",
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "reasoning_tokens",
        "estimated_cost_usd",
        "ttft_ms",
        "latency_ms",
    }


def test_turn_event_is_a_discriminated_union() -> None:
    event = EventSequencer(TURN_ID).message_delta("x")
    parsed = TypeAdapter(TurnEvent).validate_json(event.model_dump_json())
    assert parsed == event


def test_events_forbid_extra_fields() -> None:
    raw = EventSequencer(TURN_ID).message_delta("x").model_dump(mode="json")
    raw["data"]["prompt"] = "leak"
    with pytest.raises(ValidationError):
        TypeAdapter(TurnEvent).validate_python(raw)


@pytest.mark.parametrize("code", sorted(D10))
def test_each_d10_code_maps_to_retryable_and_user_action(code: str) -> None:
    data = error_data(code)  # type: ignore[arg-type]
    assert (data.retryable, data.user_action) == D10[code]
    assert data.code == code
    assert data.message == ERROR_MESSAGES[code]  # type: ignore[index]


def test_the_test_table_covers_every_gateway_code() -> None:
    assert set(D10) == set(get_args(ErrorCode.__value__)) == set(ERROR_TABLE)
    # The turn adds one code of its own, outside the gateway (D7).
    assert set(ERROR_MESSAGES) == set(D10) | {"state_conflict"}


def test_error_event_is_terminal_shape() -> None:
    event = EventSequencer(TURN_ID).error("stream_interrupted")
    assert event.model_dump(mode="json")["data"] == {
        "code": "stream_interrupted",
        "message": ERROR_MESSAGES["stream_interrupted"],
        "retryable": True,
        "user_action": "retry",
    }


def test_decision_and_response_started_have_empty_data_and_parse_back() -> None:
    """M02 D11: the two phases of a decision-first turn; the decision itself is never sent."""
    seq = EventSequencer(TURN_ID)
    events = [
        seq.turn_started(session_id=SESSION_ID, attempt=1),
        seq.decision_started(),
        seq.response_started(),
    ]
    assert [(e.type, e.seq) for e in events] == [
        ("turn_started", 1),
        ("decision_started", 2),
        ("response_started", 3),
    ]
    for event in events[1:]:
        dumped = event.model_dump(mode="json")
        assert dumped["data"] == {}
        assert TypeAdapter(TurnEvent).validate_python(dumped) == event


def test_new_error_codes_have_user_messages() -> None:
    assert error_data("decision_invalid").retryable is True
    capability = error_data("model_capability_missing")
    assert (capability.retryable, capability.user_action) == (False, "none")
    assert "another model" in capability.message


@pytest.mark.parametrize(
    ("code", "says"),
    [
        ("decision_truncated", "cut off"),
        ("decision_refused", "declined"),
        ("response_truncated", "cut off"),
    ],
)
def test_rea_122_codes_tell_the_user_what_happened(code: str, says: str) -> None:
    data = error_data(code)  # type: ignore[arg-type]
    assert says in data.message
    # Retry is offered only where a retry can help.
    assert ("Retry the turn" in data.message) is data.retryable


# --- M02 D11: post-commit events and order enforcement (REA-23) -------------------------


def _state_view() -> SessionStateView:
    return build_state_view(
        status="active",
        completion_kind=None,
        current_phase=Phase.REQUIREMENTS_CLARIFICATION,
        phase_turn_count=0,
        phase_active_ms=0,
        active_since=datetime(2026, 12, 2, tzinfo=UTC),
        state_version=4,
        exit_reasons={Phase.PROBLEM_INTRODUCTION: "candidate_request"},
        phases=snapshot().scenario.phases,
        now=datetime(2026, 12, 2, tzinfo=UTC),
    )


def _committed_sequencer() -> EventSequencer:
    seq = EventSequencer(TURN_ID)
    seq.turn_started(session_id=SESSION_ID, attempt=1)
    seq.mark_committed()
    return seq


def test_state_conflict_is_a_retryable_turn_error() -> None:
    """D7: a lost compare-and-set fails the turn; approved user action ``retry`` (2026-12-02)."""
    data = error_data("state_conflict")
    assert (data.code, data.retryable, data.user_action) == ("state_conflict", True, "retry")
    assert data.message == ERROR_MESSAGES["state_conflict"]


def test_phase_changed_serialises_from_and_parses_back() -> None:
    event = _committed_sequencer().phase_changed(
        from_phase=Phase.PROBLEM_INTRODUCTION,
        to_phase=Phase.REQUIREMENTS_CLARIFICATION,
        exit_reason="candidate_request",
        unmet_count=1,
    )
    dumped = json.loads(event.model_dump_json())
    assert dumped["type"] == "phase_changed" and dumped["seq"] == 2
    assert dumped["data"] == {
        "from": "problem_introduction",
        "to": "requirements_clarification",
        "exit_reason": "candidate_request",
        "unmet_count": 1,
    }
    assert TypeAdapter(TurnEvent).validate_json(event.model_dump_json()) == event


def test_session_state_carries_the_state_view() -> None:
    view = _state_view()
    event = _committed_sequencer().session_state(view)
    dumped = event.model_dump(mode="json")
    assert dumped["data"] == view.model_dump(mode="json")
    assert TypeAdapter(TurnEvent).validate_python(dumped) == event


def test_turn_completed_carries_the_state_version() -> None:
    message_id = uuid.uuid4()
    event = _committed_sequencer().turn_completed(assistant_message_id=message_id, state_version=5)
    assert event.model_dump(mode="json")["data"] == {
        "assistant_message_id": str(message_id),
        "state_version": 5,
    }


def test_post_commit_events_are_refused_before_the_commit() -> None:
    """M01 review (REA-111): the order is enforced, not only implied by code layout."""
    seq = EventSequencer(TURN_ID)
    seq.turn_started(session_id=SESSION_ID, attempt=1)
    with pytest.raises(RuntimeError, match="before the commit"):
        seq.session_state(_state_view())
    with pytest.raises(RuntimeError, match="before the commit"):
        seq.phase_changed(
            from_phase=Phase.PROBLEM_INTRODUCTION,
            to_phase=Phase.REQUIREMENTS_CLARIFICATION,
            exit_reason="coverage_met",
            unmet_count=0,
        )
    with pytest.raises(RuntimeError, match="before the commit"):
        seq.turn_completed(assistant_message_id=uuid.uuid4(), state_version=2)
    # A refused event takes no number.
    assert seq.error("internal_error").seq == 2


def test_an_error_is_refused_after_the_commit() -> None:
    """A committed turn never ends with ``error``."""
    with pytest.raises(RuntimeError, match="after the commit"):
        _committed_sequencer().error("internal_error")


def test_nothing_follows_the_terminal_event() -> None:
    seq = EventSequencer(TURN_ID)
    seq.error("internal_error")
    with pytest.raises(RuntimeError, match="after the terminal"):
        seq.usage_updated(_usage(), TOTALS)

    done = _committed_sequencer()
    done.turn_completed(assistant_message_id=uuid.uuid4(), state_version=2)
    with pytest.raises(RuntimeError, match="after the terminal"):
        done.session_state(_state_view())


def test_the_commit_cannot_be_marked_twice_or_after_the_end() -> None:
    seq = _committed_sequencer()
    with pytest.raises(RuntimeError):
        seq.mark_committed()
    ended = EventSequencer(TURN_ID)
    ended.error("internal_error")
    with pytest.raises(RuntimeError):
        ended.mark_committed()


def test_prompt_manifest_invalid_is_a_startup_code_never_a_turn_error() -> None:
    """M03 D14: a broken manifest stops startup (``PromptManifestError``); no turn
    can run, so no turn event may carry the code."""
    from app.content.prompts import PromptManifestError

    assert PromptManifestError("x").code == "prompt_manifest_invalid"
    assert "prompt_manifest_invalid" not in ERROR_MESSAGES


def test_the_m05_error_texts_name_their_causes() -> None:
    """REA-143: the texts of the two codes that M05 paths raise."""
    tools = ERROR_MESSAGES["tool_context_exceeded"]
    assert "tool" in tools and "Retry the turn" in tools
    # Also raised when the model cannot call tools (D4), not only for decisions.
    capability = ERROR_MESSAGES["model_capability_missing"]
    assert "structured decisions" in capability and "tool calls" in capability
    assert "new session" in capability
