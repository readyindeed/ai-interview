"""Failures of a report run that are the report's own (M06 D5, D11, A8; REA-47).

A failure inside the gateway stays an ``LlmError`` with the gateway's code. These
codes are for what only the report can see: evidence that changed after it was
frozen, and an answer that matches its schema but not the job.
"""

from typing import Literal

type ReportRunErrorCode = Literal["evidence_integrity_failed", "criterion_output_invalid"]

_RETRYABLE: dict[ReportRunErrorCode, bool] = {
    # Stored data changed: running again finds the same mismatch.
    "evidence_integrity_failed": False,
    # Another call may answer correctly.
    "criterion_output_invalid": True,
}


class ReportRunError(Exception):
    """The text is the code only: details could quote the model or the candidate."""

    def __init__(self, code: ReportRunErrorCode) -> None:
        super().__init__(code)
        self.code: ReportRunErrorCode = code
        self.retryable = _RETRYABLE[code]
