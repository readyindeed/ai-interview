"""Typed application events of one turn (M01 D8, M02 D11), independent of the transport.

The workflow yields these; the router only encodes them as SSE. Every event has
the same envelope::

    {"type": ..., "seq": 1, "turn_id": "...", "data": {...}}

``seq`` starts at 1 for each stream and increases by one per event. The order
is fixed:

    turn_started -> message_delta* -> usage_updated* -> turn_completed | error

A decision-first turn (M02, REA-19) adds two events with empty data:
``decision_started`` before the decision call and ``response_started`` before
the response call, so the order is::

    turn_started -> decision_started -> response_started -> message_delta*
                 -> usage_updated* -> turn_completed | error

The decision, its assessment note and its response brief are never sent.

``EventSequencer`` assigns ``seq`` and builds the events, so the workflow cannot
number them wrongly. ``TurnEvent`` is a Pydantic discriminated union on
``type``: a client (or a test) can parse any event back into its exact class.

No event carries prompt text, raw provider error text or key material. Error
messages are the fixed strings in ``ERROR_MESSAGES``, never exception text.
"""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.llm.errors import ERROR_TABLE, ErrorCode, UserAction
from app.observability.llm_calls import UsageTotals


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- Payloads ------------------------------------------------------------------


class TurnStartedData(_Model):
    session_id: uuid.UUID
    attempt: int = Field(ge=1)


class MessageDeltaData(_Model):
    text: str


class EmptyData(_Model):
    """No payload: the event itself is the news."""


class CallUsage(_Model):
    """One provider attempt, as its committed ``llm_calls`` row has it.

    ``llm_call_id`` is the row id. ``None`` means unknown, never zero (D13):
    ``estimated_cost_usd`` is ``None`` for an unpriced model or incomplete usage.
    """

    llm_call_id: uuid.UUID
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    reasoning_tokens: int | None
    estimated_cost_usd: float | None
    ttft_ms: float | None
    latency_ms: float | None


class UsageUpdatedData(_Model):
    call: CallUsage
    # The session's totals right after this call's row committed (D13).
    session_totals: UsageTotals


class TurnCompletedData(_Model):
    assistant_message_id: uuid.UUID


class ErrorData(_Model):
    code: ErrorCode
    message: str
    retryable: bool
    user_action: UserAction


# --- Events ----------------------------------------------------------------------


class _Envelope(_Model):
    seq: int = Field(ge=1)
    turn_id: uuid.UUID


class TurnStarted(_Envelope):
    type: Literal["turn_started"] = "turn_started"
    data: TurnStartedData


class DecisionStarted(_Envelope):
    type: Literal["decision_started"] = "decision_started"
    data: EmptyData = EmptyData()


class ResponseStarted(_Envelope):
    type: Literal["response_started"] = "response_started"
    data: EmptyData = EmptyData()


class MessageDelta(_Envelope):
    type: Literal["message_delta"] = "message_delta"
    data: MessageDeltaData


class UsageUpdated(_Envelope):
    type: Literal["usage_updated"] = "usage_updated"
    data: UsageUpdatedData


class TurnCompleted(_Envelope):
    type: Literal["turn_completed"] = "turn_completed"
    data: TurnCompletedData


class TurnError(_Envelope):
    type: Literal["error"] = "error"
    data: ErrorData


type TurnEvent = Annotated[
    TurnStarted
    | DecisionStarted
    | ResponseStarted
    | MessageDelta
    | UsageUpdated
    | TurnCompleted
    | TurnError,
    Field(discriminator="type"),
]


# --- Errors (D10) --------------------------------------------------------------------

# What the user reads. Fixed text: never exception or provider text.
ERROR_MESSAGES: dict[ErrorCode, str] = {
    "provider_key_missing": "No API key is configured for this provider.",
    "provider_auth_failed": "The provider rejected the API key.",
    "provider_permission_denied": "The API key is not allowed to use this model.",
    "provider_quota_exhausted": "The provider account has no quota left.",
    "model_not_found": "The provider does not know the configured model.",
    "context_too_large": "The conversation is too long for this model.",
    "content_policy": "The provider refused this content.",
    "provider_bad_request": "The provider rejected the request.",
    "provider_rate_limited": "The provider is rate limiting requests. Wait a moment, then retry.",
    "provider_unavailable": "The provider could not be reached. Retry the turn.",
    "provider_timeout": "The provider did not answer in time. Retry the turn.",
    "stream_interrupted": "The answer was interrupted. Retry the turn.",
    "internal_error": "Something went wrong on our side. Retry the turn.",
    "decision_invalid": "The interviewer's decision could not be read. Retry the turn.",
    "model_capability_missing": "This session's model cannot make structured decisions. "
    "Start a new session with another model.",
}
if set(ERROR_MESSAGES) != set(ERROR_TABLE):  # every D10 code has exactly one message
    raise RuntimeError("ERROR_MESSAGES and the D10 table disagree")


def error_data(code: ErrorCode) -> ErrorData:
    """The D10 row for ``code``: whether the user may retry and what to do next."""
    retryable, user_action = ERROR_TABLE[code]
    return ErrorData(
        code=code, message=ERROR_MESSAGES[code], retryable=retryable, user_action=user_action
    )


# --- Sequencing ----------------------------------------------------------------------


class EventSequencer:
    """Builds the events of one stream and numbers them 1, 2, 3, ..."""

    def __init__(self, turn_id: uuid.UUID) -> None:
        self._turn_id = turn_id
        self._seq = 0

    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def turn_started(self, *, session_id: uuid.UUID, attempt: int) -> TurnStarted:
        return TurnStarted(
            seq=self._next(),
            turn_id=self._turn_id,
            data=TurnStartedData(session_id=session_id, attempt=attempt),
        )

    def decision_started(self) -> DecisionStarted:
        return DecisionStarted(seq=self._next(), turn_id=self._turn_id)

    def response_started(self) -> ResponseStarted:
        return ResponseStarted(seq=self._next(), turn_id=self._turn_id)

    def message_delta(self, text: str) -> MessageDelta:
        return MessageDelta(
            seq=self._next(), turn_id=self._turn_id, data=MessageDeltaData(text=text)
        )

    def usage_updated(self, call: CallUsage, session_totals: UsageTotals) -> UsageUpdated:
        return UsageUpdated(
            seq=self._next(),
            turn_id=self._turn_id,
            data=UsageUpdatedData(call=call, session_totals=session_totals),
        )

    def turn_completed(self, *, assistant_message_id: uuid.UUID) -> TurnCompleted:
        return TurnCompleted(
            seq=self._next(),
            turn_id=self._turn_id,
            data=TurnCompletedData(assistant_message_id=assistant_message_id),
        )

    def error(self, code: ErrorCode) -> TurnError:
        return TurnError(seq=self._next(), turn_id=self._turn_id, data=error_data(code))
