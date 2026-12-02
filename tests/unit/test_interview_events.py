"""Typed turn events (M01 D8): envelope, sequencing and the D10 error mapping."""

import uuid
from typing import get_args

import pytest
from pydantic import TypeAdapter, ValidationError

from app.interview.events import (
    ERROR_MESSAGES,
    CallUsage,
    EventSequencer,
    TurnEvent,
    UsageTotals,
    error_data,
)
from app.llm.errors import ERROR_TABLE, ErrorCode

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
        seq.turn_completed(assistant_message_id=uuid.uuid4()),
    ]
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
    assert set(ERROR_MESSAGES) == set(D10)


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
