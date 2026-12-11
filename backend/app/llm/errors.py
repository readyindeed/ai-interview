"""Errors raised across the AI boundary (M01 D10).

Each ``LlmError`` has a ``code`` from the D10 table, which fixes two things the
caller shows the user:

* ``retryable``: the user may press Retry. It never means an automatic retry
  after output has started.
* ``user_action``: what the user should do next.

``transient`` is separate and only for the gateway: the error may go away by
itself, so the gateway may retry it automatically before the first text delta
(rate limits, connection and server errors, and a timeout raised by the
provider SDK). ``retry_after`` is the provider's hint in seconds, if it sent one.

``before_call`` marks a refusal raised before any request reached the provider:
a missing or blank key, or a request for another provider. The gateway writes no
attempt record for it (REA-113, M01 D5: one row per provider attempt); it logs
``llm_call_refused`` instead. Such a refusal is never transient.

Messages are fixed, safe strings. They never contain request content (prompts,
candidate text, model output) or raw provider error text, because errors end up
in logs and events.
"""

from typing import Any, Literal, get_args

type ErrorCode = Literal[
    "provider_key_missing",
    "provider_auth_failed",
    "provider_permission_denied",
    "provider_quota_exhausted",
    "model_not_found",
    "context_too_large",
    "content_policy",
    "provider_bad_request",
    "provider_rate_limited",
    "provider_unavailable",
    "provider_timeout",
    "stream_interrupted",
    "internal_error",
    # M02 D9: the structured call.
    "decision_invalid",
    "model_capability_missing",
    # REA-122: why a structured decision or a streamed reply ended early.
    "decision_truncated",
    "decision_refused",
    "response_truncated",
    # M03 D14: context assembly and phase summaries (raised from M03-T02/T03 on).
    "context_budget_exceeded",
    "context_window_unknown",
    "phase_summary_failed",
    "phase_summary_invalid",
    # M05 D2, D6 (REA-80): the turn's tool loop hit LangGraph's recursion limit.
    "agent_loop_aborted",
    # M05 D15 (REA-143): a later decision step's tool results do not fit.
    "tool_context_exceeded",
]
type UserAction = Literal[
    "configure_key", "check_provider_account", "edit_input", "retry", "wait_and_retry", "none"
]

# code -> (retryable, user_action), as in the D10 table.
ERROR_TABLE: dict[ErrorCode, tuple[bool, UserAction]] = {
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
    # The model's structured answer did not parse. No repair call; the user may retry.
    "decision_invalid": (True, "retry"),
    # The session's model cannot answer with a strict JSON schema. Its models are
    # frozen (D11), so only a new session with another model helps: "none" here,
    # the message says so (D9's "choose another model").
    "model_capability_missing": (False, "none"),
    # REA-122 (approved 2026-12-03). A provider filter on either call is the
    # existing ``content_policy``. None of these is retried automatically.
    # The answer hit the output limit (``finish_reason = length``) before it was
    # complete JSON. A retry may come out shorter.
    "decision_truncated": (True, "retry"),
    # The model refused to answer (``message.refusal``). The same input would
    # most likely be refused again.
    "decision_refused": (False, "edit_input"),
    # The streamed reply hit the output limit. Never committed; the user may retry.
    "response_truncated": (True, "retry"),
    # M03 D14 (REA-18). The turn's own codes, kept here with the gateway's so the
    # turn's existing ``LlmError`` path carries them. ``prompt_manifest_invalid``
    # is not here: it stops startup (``app.content.prompts``), so no turn runs.
    # Essential context (P0, P1, the last 8 messages) does not fit the budget.
    # ``none``, not ``edit_input`` (M03 A16, REA-127): the overflow is usually
    # earlier-phase data that no edit of the message can shrink.
    "context_budget_exceeded": (False, "none"),
    # Neither LiteLLM nor ``APP_<PROVIDER>_MAX_INPUT_TOKENS`` gives the model's window.
    "context_window_unknown": (False, "none"),
    # The summary call of a completed phase failed (provider or transport).
    "phase_summary_failed": (True, "retry"),
    # The summary call's output failed schema validation. No repair call.
    "phase_summary_invalid": (True, "retry"),
    # M05 D2 (REA-80). The explicit counters end the loop long before the
    # graph's ``recursion_limit`` (25); reaching it is a bug. Retryable: a
    # retry starts a new attempt with a fresh budget.
    "agent_loop_aborted": (True, "retry"),
    # M05 D15, decided 2026-12-11 (REA-143). The pack fitted at the first step;
    # the tool messages of this attempt pushed a later step over the budget.
    # Retryable: a retry starts a new attempt with a fresh tool budget, and the
    # model may ask for fewer or smaller results. ``context_budget_exceeded``
    # stays the code of an essential context that does not fit (M03).
    "tool_context_exceeded": (True, "retry"),
}
if set(ERROR_TABLE) != set(get_args(ErrorCode.__value__)):  # every code has exactly one row
    raise RuntimeError("ERROR_TABLE and ErrorCode disagree")


class LlmError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: ErrorCode,
        transient: bool = False,
        retry_after: float | None = None,
        retryable: bool | None = None,
        before_call: bool = False,
    ) -> None:
        if code not in ERROR_TABLE:
            raise ValueError(f"unknown LlmError code: {code!r}")
        if retry_after is not None and not transient:
            raise ValueError("retry_after only makes sense for a transient error")
        if before_call and transient:
            raise ValueError("a refusal before any call is never transient")
        super().__init__(message)
        default_retryable, self.user_action = ERROR_TABLE[code]
        self.code: ErrorCode = code
        # A subclass may narrow the table, never widen it (ProviderMismatchError).
        self.retryable: bool = default_retryable if retryable is None else retryable
        self.transient = transient
        self.retry_after = retry_after
        self.before_call = before_call

    def __reduce__(self) -> tuple[Any, ...]:
        # Exception's default rebuilds with ``cls(*args)``, which our keyword-only
        # constructors reject. Rebuild from the stored message and attributes instead,
        # so deepcopy and pickle (state copies, checkpoints) keep working.
        return (_rebuild, (type(self), self.args, self.__dict__))


def _rebuild[E: LlmError](cls: type[E], args: tuple[Any, ...], state: dict[str, Any]) -> E:
    error = cls.__new__(cls)
    Exception.__init__(error, *args)
    error.__dict__.update(state)
    return error


class ProviderMismatchError(LlmError):
    """A provider other than the session's was asked for. Never rerouted.

    A programming error, not a provider failure: retrying cannot help.
    """

    def __init__(self, *, expected: str, actual: str) -> None:
        super().__init__(
            f"provider mismatch: the session uses {expected!r}, got {actual!r}",
            code="internal_error",
            retryable=False,
            before_call=True,
        )


class AdapterError(LlmError):
    """A failure inside an adapter, already mapped to a D10 code."""
