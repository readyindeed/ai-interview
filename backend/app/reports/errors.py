"""Failures of a report run that are the report's own (M06 D5, D7, D11, A8; REA-47, REA-58).

A failure inside the gateway stays an ``LlmError`` with the gateway's code. These
codes are for what only the report can see: evidence that changed after it was
frozen, an answer that matches its schema but not the job, and a job that is not
running any more when its report is ready.
"""

from typing import Literal, get_args

from app.llm.errors import ERROR_TABLE, UserAction

type ReportRunErrorCode = Literal[
    "evidence_integrity_failed",
    "criterion_output_invalid",
    "synthesis_output_invalid",
    "invalid_job_state",
]

RETRYABLE: dict[ReportRunErrorCode, bool] = {
    # Stored data changed: running again finds the same mismatch.
    "evidence_integrity_failed": False,
    # Another call may answer correctly.
    "criterion_output_invalid": True,
    "synthesis_output_invalid": True,
    # Something else ended the job meanwhile; its own state says what can be done.
    "invalid_job_state": False,
}


class ReportRunError(Exception):
    """The text is the code only: details could quote the model or the candidate."""

    def __init__(self, code: ReportRunErrorCode) -> None:
        super().__init__(code)
        self.code: ReportRunErrorCode = code
        self.retryable = RETRYABLE[code]


# --- a failed job (M06 A8, A22; REA-64) --------------------------------------------------------

# Not retryable, but the user can fix the cause and then resume (A22).
_FIXABLE: frozenset[UserAction] = frozenset({"configure_key", "check_provider_account"})


def failure_resumable(code: str | None) -> bool:
    """Whether a job that failed with ``code`` may be resumed.

    A gateway code follows ``ERROR_TABLE`` plus the fixable actions of A22; a report
    code follows ``RETRYABLE``. Anything else, including no code, is not resumable.
    """
    if code in ERROR_TABLE:
        retryable, action = ERROR_TABLE[code]
        return retryable or action in _FIXABLE
    if code in RETRYABLE:
        return RETRYABLE[code]
    return False


_REPORT_MESSAGES: dict[ReportRunErrorCode, str] = {
    "evidence_integrity_failed": "The interview data changed after the report was requested.",
    "criterion_output_invalid": "A criterion's evaluation could not be used. Resume the report "
    "to try again.",
    "synthesis_output_invalid": "The report's feedback could not be used. Resume the report to "
    "try again.",
    "invalid_job_state": "The report job was ended before its report was stored.",
}
if set(_REPORT_MESSAGES) != set(get_args(ReportRunErrorCode.__value__)):
    raise RuntimeError("every report code needs a message")

_ACTION_MESSAGES: dict[UserAction, str] = {
    "configure_key": "The provider did not accept the API key. Enter a valid key, then resume "
    "the report.",
    "check_provider_account": "The provider account cannot run this model now. Check the "
    "account, then resume the report.",
    "retry": "The report could not finish. Resume it to try again.",
    "wait_and_retry": "The provider is rate limiting requests. Wait a moment, then resume the "
    "report.",
    "edit_input": "The session's model could not evaluate this interview.",
    "none": "The session's model could not evaluate this interview.",
}


def failure_message(code: str) -> str:
    """The fixed text stored with a failed job: never exception or provider text."""
    if code in _REPORT_MESSAGES:
        return _REPORT_MESSAGES[code]
    if code in ERROR_TABLE:
        return _ACTION_MESSAGES[ERROR_TABLE[code][1]]
    return _ACTION_MESSAGES["none"]
