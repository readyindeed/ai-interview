"""Every number of the context budget, in one place (M03 D8, D9, D10, A7).

T08 (token-estimate calibration) and M07 re-validate these values here, and
only here. The D8 numbers are "decided now; re-validate": they stay provisional
until the keyless T08 results (REA-36) confirm them.

* ``TASK_MAX_OUTPUT_TOKENS`` is the ``max_output_tokens`` each call sends. The
  output reserve ``R`` reads the same values (A7), and so do the calls
  (``app.interview.workflow.turn_graph`` and ``app.context.summaries``), so the
  reserve and the request cannot drift apart. The decision limit stays 1024 for
  M03 (decided 2026-12-04); raising it needs a new approval.
* ``TASK_INPUT_CAPS`` caps the input budget whatever the model window.
* ``SAFETY_MARGIN_PERCENT`` is ``m`` as a whole percentage, so the budget is
  integer arithmetic and the same on every platform (no float rounding).
* ``KEEP_LAST_MESSAGES`` current-phase messages stay verbatim under P2
  compression; ``CONDENSED_SUMMARY_CHARS`` is how much of a prior-phase
  ``summary_text`` P3 compression keeps.
* Text longer than ``THREAD_COUNT_CHARS`` is counted in a thread (D9).
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

# The tasks that get a context budget: the two turn calls and the phase summary.
type BudgetTask = Literal["decision", "response", "summary"]

TASK_MAX_OUTPUT_TOKENS: Mapping[BudgetTask, int] = MappingProxyType(
    {"decision": 1024, "response": 1024, "summary": 2048}
)
TASK_INPUT_CAPS: Mapping[BudgetTask, int] = MappingProxyType(
    {"decision": 24_000, "response": 12_000, "summary": 32_000}
)
SAFETY_MARGIN_PERCENT: Mapping[str, int] = MappingProxyType(
    {"openai": 10, "baseten": 20, "anthropic": 20, "gemini": 20}
)
KEEP_LAST_MESSAGES = 8
CONDENSED_SUMMARY_CHARS = 300
THREAD_COUNT_CHARS = 50_000
