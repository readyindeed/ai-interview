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

The commit (REA-23, D11) adds two events that come only after the commit
transaction returned, and gives ``turn_completed`` the new ``state_version``::

    ... -> usage_updated* -> phase_changed? -> session_state -> turn_completed

``EventSequencer`` enforces this order instead of trusting the code layout
(M01 review, REA-111): ``phase_changed``, ``session_state`` and
``turn_completed`` are refused until the caller marks the commit, ``error`` is
refused after it, and nothing follows a terminal event.

``EventSequencer`` assigns ``seq`` and builds the events, so the workflow cannot
number them wrongly. ``TurnEvent`` is a Pydantic discriminated union on
``type``: a client (or a test) can parse any event back into its exact class.

No event carries prompt text, raw provider error text or key material. Error
messages are the fixed strings in ``ERROR_MESSAGES``, never exception text.
"""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.interview.domain.decision import TurnExitReason
from app.interview.domain.phases import Phase
from app.interview.domain.state import SessionStateView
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
    # The session's version after the commit: the next lifecycle call sends it (D11).
    state_version: int = Field(ge=1)


class PhaseChangedData(_Model):
    """A committed phase exit. ``from`` is a Python keyword, hence the aliases."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", serialize_by_alias=True, validate_by_name=True
    )

    from_phase: Phase = Field(alias="from")
    to_phase: Phase = Field(alias="to")
    exit_reason: TurnExitReason
    unmet_count: int = Field(ge=0)


# Codes a turn can end with: the gateway's (D10) plus the commit's own
# ``state_conflict`` (D7), which is not a provider error.
type TurnErrorCode = ErrorCode | Literal["state_conflict"]

TURN_ERROR_TABLE: dict[TurnErrorCode, tuple[bool, UserAction]] = {
    code: row for code, row in ERROR_TABLE.items()
}
# Retryable (spec §10), user action ``retry`` (approved 2026-12-02). If the
# session really was paused or finished, the retry answers 409 with that code.
TURN_ERROR_TABLE["state_conflict"] = (True, "retry")


class ErrorData(_Model):
    code: TurnErrorCode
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


class PhaseChanged(_Envelope):
    type: Literal["phase_changed"] = "phase_changed"
    data: PhaseChangedData


class SessionState(_Envelope):
    type: Literal["session_state"] = "session_state"
    data: SessionStateView


type TurnEvent = Annotated[
    TurnStarted
    | DecisionStarted
    | ResponseStarted
    | MessageDelta
    | UsageUpdated
    | PhaseChanged
    | SessionState
    | TurnCompleted
    | TurnError,
    Field(discriminator="type"),
]


# --- Errors (D10) --------------------------------------------------------------------

# What the user reads. Fixed text: never exception or provider text.
ERROR_MESSAGES: dict[TurnErrorCode, str] = {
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
    "model_capability_missing": "This session's model cannot do what the interviewer needs "
    "in this phase (structured decisions or tool calls). Start a new session with another "
    "model.",
    "decision_truncated": "The interviewer's decision was cut off at the output limit. "
    "Retry the turn.",
    "decision_refused": "The interviewer model declined to respond to this message.",
    "response_truncated": "The answer was cut off at the output limit. Retry the turn.",
    "context_budget_exceeded": "The interview context has grown too large for this model. "
    "If your message is long, shorten it; otherwise finish the interview, or start a new "
    "session with a model that has a larger context.",
    "context_window_unknown": "The context size of this model is unknown. "
    "Set APP_<PROVIDER>_MAX_INPUT_TOKENS for it, or start a new session with another model.",
    "phase_summary_failed": "The summary of the previous phase could not be made. Retry the turn.",
    "phase_summary_invalid": "The summary of the previous phase could not be read. Retry the turn.",
    "state_conflict": "The session changed while this turn ran. Retry the turn.",
    "agent_loop_aborted": "The interviewer's decision did not finish. Retry the turn.",
    "tool_context_exceeded": "The interviewer's tool results did not fit this model's context. "
    "Retry the turn; if it happens again, finish the interview or start a new session with a "
    "model that has a larger context.",
}
if set(ERROR_MESSAGES) != set(TURN_ERROR_TABLE):  # every code has exactly one message
    raise RuntimeError("ERROR_MESSAGES and the turn error table disagree")


def error_data(code: TurnErrorCode) -> ErrorData:
    """The table row for ``code``: whether the user may retry and what to do next."""
    retryable, user_action = TURN_ERROR_TABLE[code]
    return ErrorData(
        code=code, message=ERROR_MESSAGES[code], retryable=retryable, user_action=user_action
    )


# --- Sequencing ----------------------------------------------------------------------


class EventSequencer:
    """Builds the events of one stream, numbers them 1, 2, 3, ... and refuses an
    event out of the D11 order with ``RuntimeError`` (a bug, never bad input).

    A refused event takes no number.
    """

    def __init__(self, turn_id: uuid.UUID) -> None:
        self._turn_id = turn_id
        self._seq = 0
        self._committed = False
        self._ended = False

    def _next(self, *, terminal: bool = False) -> int:
        if self._ended:
            raise RuntimeError("no event may come after the terminal event")
        self._seq += 1
        self._ended = terminal
        return self._seq

    def _require_commit(self) -> None:
        if not self._committed:
            raise RuntimeError("a post-commit event was built before the commit returned")

    def mark_committed(self) -> None:
        """The commit transaction has returned: post-commit events may follow."""
        if self._committed or self._ended:
            raise RuntimeError("the commit is marked once, before the terminal event")
        self._committed = True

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

    def phase_changed(
        self,
        *,
        from_phase: Phase,
        to_phase: Phase,
        exit_reason: TurnExitReason,
        unmet_count: int,
    ) -> PhaseChanged:
        self._require_commit()
        data = PhaseChangedData.model_validate(
            {
                "from": from_phase,
                "to": to_phase,
                "exit_reason": exit_reason,
                "unmet_count": unmet_count,
            }
        )
        return PhaseChanged(seq=self._next(), turn_id=self._turn_id, data=data)

    def session_state(self, view: SessionStateView) -> SessionState:
        self._require_commit()
        return SessionState(seq=self._next(), turn_id=self._turn_id, data=view)

    def turn_completed(
        self, *, assistant_message_id: uuid.UUID, state_version: int
    ) -> TurnCompleted:
        self._require_commit()
        return TurnCompleted(
            seq=self._next(terminal=True),
            turn_id=self._turn_id,
            data=TurnCompletedData(
                assistant_message_id=assistant_message_id, state_version=state_version
            ),
        )

    def error(self, code: TurnErrorCode) -> TurnError:
        if self._committed:
            raise RuntimeError("a turn cannot end with an error after the commit")
        return TurnError(
            seq=self._next(terminal=True), turn_id=self._turn_id, data=error_data(code)
        )
