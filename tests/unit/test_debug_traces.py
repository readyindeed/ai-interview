"""Debug traces without a database: toggle, redaction, size cap, writer (M03 D11; REA-46)."""

import asyncio
import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import structlog

from app.llm.contracts import (
    AttemptTrace,
    ChatMessage,
    Correlation,
    LlmRequest,
    PromptRef,
    TraceValidationFailure,
)
from app.observability import debug_traces
from app.observability.debug_traces import (
    MAX_PAYLOAD_BYTES,
    REDACTION_VERSION,
    DebugTraceWriter,
    DebugTracing,
    cap_payload,
    redact_payload,
)
from app.observability.logging import REDACTED, known_secrets

SENTINEL = "SENTINEL-provider-key-91c2e7"  # not a real credential
SK_KEY = "sk-proj-" + "A1b2C3d4E5f6G7h8J9k0"  # shape of an OpenAI key, not a real one


@pytest.fixture
def loaded_sentinel() -> Iterator[str]:
    known_secrets.put("test:debug-traces", SENTINEL)
    yield SENTINEL
    known_secrets.put("test:debug-traces", None)


# --- Toggle -------------------------------------------------------------------------


def test_the_toggle_is_off_by_default_and_can_be_switched() -> None:
    toggle = DebugTracing()
    assert toggle.enabled is False
    toggle.set(enabled=True)
    assert toggle.enabled is True
    toggle.set(enabled=False)
    assert toggle.enabled is False


# --- Redaction ----------------------------------------------------------------------


def test_a_loaded_secret_and_an_sk_key_are_removed_from_every_string(loaded_sentinel: str) -> None:
    payload = {
        "messages": [{"role": "user", "content": f"my key is {loaded_sentinel} and {SK_KEY}"}],
        "nested": {"list": [f"x{loaded_sentinel}y"]},
    }
    redacted = json.dumps(redact_payload(payload))
    assert loaded_sentinel not in redacted
    assert SK_KEY not in redacted
    assert REDACTED in redacted


def test_authorization_headers_are_removed_whatever_their_case(loaded_sentinel: str) -> None:
    payload = {
        "headers": {
            "Authorization": f"Bearer {loaded_sentinel}",
            "proxy-authorization": "Basic abc",
            "Accept": "application/json",
        },
        "authorization": "x",
    }
    redacted = redact_payload(payload)
    assert redacted == {"headers": {"Accept": "application/json"}}


def test_an_authorization_header_quoted_in_text_is_masked() -> None:
    text = "request failed; headers: Authorization: Bearer abcdefghijklmnop1234, other: x"
    redacted = redact_payload({"error": text})["error"]
    assert "abcdefghijklmnop1234" not in redacted
    assert "other: x" in redacted


def test_reasoning_and_thinking_are_stripped() -> None:
    payload = {
        "reasoning_content": "hidden",
        "thinking": "hidden",
        "thinking_blocks": [{"text": "hidden"}],
        "reasoning": "hidden",
        "text": "<think>hidden</think>Answer. <thinking>\nhidden\n</thinking>Done.",
        "cut": "Start <think>hidden but cut off",
        "usage": {"reasoning_tokens": 12},
    }
    redacted = redact_payload(payload)
    assert "hidden" not in json.dumps(redacted)
    assert redacted["text"] == "Answer. Done."
    assert redacted["cut"] == "Start "
    # A count is not reasoning text: it stays.
    assert redacted["usage"] == {"reasoning_tokens": 12}


def test_numbers_under_sensitive_keys_are_kept_and_strings_are_masked() -> None:
    """Decided on REA-46 (S3): a number or bool cannot carry a key, so token counts
    in ``context_meta`` stay readable; a string under such a key is still masked."""
    payload = {
        "max_output_tokens": 1024,
        "estimated_input_tokens": 300,
        "tokenizer_fallback": False,
        "items": [{"item_id": "a", "tokens": 5}],
        "api_key": "plain-text-value",
        "token": None,
    }
    assert redact_payload(payload) == {
        "max_output_tokens": 1024,
        "estimated_input_tokens": 300,
        "tokenizer_fallback": False,
        "items": [{"item_id": "a", "tokens": 5}],
        "api_key": REDACTED,
        "token": None,
    }


def test_text_postgres_jsonb_cannot_hold_is_replaced() -> None:
    redacted = redact_payload({"text": "a\x00b\ud800c"})
    json.dumps(redacted, ensure_ascii=False).encode("utf-8")  # does not raise
    assert "\x00" not in redacted["text"]


# --- Size cap -----------------------------------------------------------------------


def test_a_small_payload_is_kept_whole() -> None:
    capped = cap_payload({"a": "b"})
    assert capped.payload == {"a": "b"}
    assert capped.truncated is False
    assert capped.payload_bytes == len(b'{"a":"b"}')


def test_a_payload_over_256_kib_is_cut_and_marked() -> None:
    big = {"text": 'é"' * (MAX_PAYLOAD_BYTES // 2)}  # escapes and multi-byte characters
    original = len(json.dumps(big, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    capped = cap_payload(big)
    assert capped.truncated is True
    assert capped.payload_bytes == original > MAX_PAYLOAD_BYTES
    stored = json.dumps(capped.payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(stored) <= MAX_PAYLOAD_BYTES
    prefix = capped.payload["truncated_json"]
    assert isinstance(prefix, str) and prefix.startswith('{"text":"é')
    assert len(prefix) > MAX_PAYLOAD_BYTES // 4  # cut, not emptied


# --- Writer -------------------------------------------------------------------------


class _BrokenSessionmaker:
    def __call__(self) -> Any:
        raise RuntimeError(f"connection refused, key {SENTINEL}")


def _writer() -> DebugTraceWriter:
    return DebugTraceWriter(
        _BrokenSessionmaker(),  # type: ignore[arg-type]
        session_id=uuid.uuid4(),
        turn_id=uuid.uuid4(),
        execution_id=uuid.uuid4(),
    )


async def test_a_failing_write_is_logged_and_never_raised(
    loaded_sentinel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with structlog.testing.capture_logs() as logs:
        # A fresh logger: one an earlier test cached would bypass ``capture_logs``.
        monkeypatch.setattr(debug_traces, "logger", structlog.stdlib.get_logger("test"))
        await _writer().write("prompt_rendered", {"messages": []})
    (entry,) = [e for e in logs if e["event"] == "debug_trace_write_failed"]
    assert entry["kind"] == "prompt_rendered"
    assert entry["error_type"] == "RuntimeError"
    assert loaded_sentinel not in json.dumps(entry, default=str)


async def test_the_writer_does_not_swallow_cancellation() -> None:
    class _Hanging:
        def __call__(self) -> Any:
            raise asyncio.CancelledError

    writer = DebugTraceWriter(
        _Hanging(),  # type: ignore[arg-type]
        session_id=uuid.uuid4(),
        turn_id=None,
        execution_id=uuid.uuid4(),
    )
    with pytest.raises(asyncio.CancelledError):
        await writer.write("llm_request", {})


def test_the_redaction_version_is_set() -> None:
    assert REDACTION_VERSION


# --- Attempt payloads ---------------------------------------------------------------


def _trace(**overrides: Any) -> AttemptTrace:
    request = LlmRequest(
        provider="openai",
        model="m",
        messages=[ChatMessage(role="user", content="hi")],
        task="decision",
        profile="fast",
        max_output_tokens=1024,
        prompt_ref=PromptRef(
            prompt_id="decision", prompt_version="decision@3", prompt_sha256="0" * 64
        ),
        correlation=Correlation(),
    )
    values: dict[str, Any] = {
        "call_id": uuid.uuid4(),
        "recorded": True,
        "request": request,
        "attempt": 1,
        "status": "failed",
        "error_code": "decision_invalid",
        "response_text": "{not json",
        "finish_reason": "stop",
        "usage": None,
        "model_reported": "fake-model",
        "validation_failure": TraceValidationFailure(
            schema_name="InterviewDecision", error="1 validation error", content="{not json"
        ),
    }
    values.update(overrides)
    return AttemptTrace(**values)


def test_an_attempt_becomes_request_response_and_validation_payloads() -> None:
    trace = _trace()
    payloads = DebugTraceWriter.attempt_payloads(trace)
    assert [kind for kind, _ in payloads] == ["llm_request", "llm_response", "validation_failure"]
    request = payloads[0][1]
    assert request["messages"] == [{"role": "user", "content": "hi"}]
    assert request["max_output_tokens"] == 1024 and request["model"] == "m"
    response = payloads[1][1]
    assert response["status"] == "failed" and response["error_code"] == "decision_invalid"
    assert response["text"] == "{not json"
    assert payloads[2][1]["schema_name"] == "InterviewDecision"


def test_a_valid_attempt_has_no_validation_payload() -> None:
    trace = _trace(status="succeeded", error_code=None, validation_failure=None)
    assert [kind for kind, _ in DebugTraceWriter.attempt_payloads(trace)] == [
        "llm_request",
        "llm_response",
    ]
