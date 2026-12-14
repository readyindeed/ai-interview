"""Every number of the context budget, in one place (M03 D8, D9, D10, A7).

T08 (token-estimate calibration) and M07 re-validate these values here, and
only here.

The safety margins follow M03 A14 (decided 2026-12-04, REA-124), from the T08
measurements (REA-36, ``docs/development/experiments/M03-token-calibration.md``):

* ``openai`` 15%: ``gpt-5.4-mini`` needed 5.2% near the budget; the rule adds 5
  points of buffer and rounds up to a multiple of 5.
* ``baseten`` stays 20%. Only DeepSeek was measured (it needed 0%); GLM counts
  with the ``cl100k_base`` fallback and was not measured. Lowering it needs more
  evidence, such as a GLM measurement or real-session data.
* ``anthropic`` and ``gemini`` stay 20% until M07a measures them.

* ``TASK_MAX_OUTPUT_TOKENS`` is the ``max_output_tokens`` each call sends. The
  output reserve ``R`` reads the same values (A7), and so do the calls
  (``app.interview.workflow.turn_graph`` and ``app.context.summaries``), so the
  reserve and the request cannot drift apart. The decision limit is 2,048
  (REA-158, M07 task-level decision, approved 2026-12-14): Baseten decisions
  repeatedly truncated at 1,024 including their reasoning tokens. Reasoning
  effort stays unchanged; small windows have less input room. The synthesis
  limit is 6,144 (M06 A30, decided 2026-12-12, REA-147): with Baseten's default
  reasoning one of twelve answers hit the former 3,072 (REA-145). Report tasks
  send no reasoning effort, so the model's own reasoning counts against it.
* ``TASK_INPUT_CAPS`` caps the input budget whatever the model window. M03 A16
  (decided 2026-12-06, REA-127) sets them so that the context that is never
  compressed fits in the worst case the input limits allow: the D6 facts of
  five phases (P0), the last eight messages at their limits (P2) and, for the
  summary, a deep dive at its turn limit (D5). Measured locally in
  ``tests/unit/test_context_worst_case.py``: about 34k (decision), 33k
  (response) and 47k (summary) tokens with the fake estimate; 31k, 30k and
  42k with LiteLLM's counter for both default models. Text that tokenizes
  worse than this English still has P2 elision left in the last phase.
  Decision and response share one cap, so a response rarely fails after its
  paid decision call. A cap is no
  reservation: a pack only grows with its content, so typical calls cost the
  same. The window formula is far above the caps for both default models.
  The report calls have 160,000 (M06 A7, raised from 64,000 on 2026-12-11,
  REA-47): they send the transcript of all six phases, about 117k tokens with
  LiteLLM's counter when every turn and message is at its limit. Measured in
  ``tests/unit/test_report_evaluation.py``.
* ``SAFETY_MARGIN_PERCENT`` is ``m`` as a whole percentage, so the budget is
  integer arithmetic and the same on every platform (no float rounding).
* ``KEEP_LAST_MESSAGES`` current-phase messages stay verbatim under P2
  compression; ``CONDENSED_SUMMARY_CHARS`` is how much of a prior-phase
  ``summary_text`` P3 compression keeps.
* Text longer than ``THREAD_COUNT_CHARS`` is counted in a thread (D9).
* ``CANVAS_TOKEN_TARGET`` (M04 D12, approved 2026-12-06; kept as a soft target
  on 2026-12-09, REA-133, after live runs measured the eval's canvas items at
  48 to 621 tokens): over it, the canvas projection drops descriptions, then
  attributes (``app.interview.workflow.packing``). It is a target, not a cap:
  the labels-only projection is sent whatever its size, and the call's input
  budget decides (``context_budget_exceeded``).
* ``TOOL_OBSERVATION_RESERVE_TOKENS`` (M05 D15, kept as decided on 2026-12-10,
  REA-80): the first decision step of a phase with tools fits its pack into
  the decision budget less this reserve, so the tool messages of the later
  steps (at most 5 results of at most 4096 bytes, and the calls) have room.
  The later steps are then checked on their real size. With the never-
  compressed worst case above (34k fake, 31k LiteLLM) the margin is thin; that
  case fails with ``context_budget_exceeded`` instead of cutting essentials.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

# The tasks that get a context budget: the two turn calls, the phase summary and
# the report calls.
type BudgetTask = Literal[
    "decision",
    "response",
    "summary",
    "report_criterion_eval",
    "report_single_pass_eval",
    "report_synthesis",
]

TASK_MAX_OUTPUT_TOKENS: Mapping[BudgetTask, int] = MappingProxyType(
    {
        "decision": 2048,
        "response": 1024,
        "summary": 2048,
        "report_criterion_eval": 2048,
        "report_single_pass_eval": 8192,
        "report_synthesis": 6144,
    }
)
TASK_INPUT_CAPS: Mapping[BudgetTask, int] = MappingProxyType(
    {
        "decision": 40_000,
        "response": 40_000,
        "summary": 64_000,
        "report_criterion_eval": 160_000,
        "report_single_pass_eval": 160_000,
        "report_synthesis": 160_000,
    }
)
SAFETY_MARGIN_PERCENT: Mapping[str, int] = MappingProxyType(
    {"openai": 15, "baseten": 20, "anthropic": 20, "gemini": 20}
)
KEEP_LAST_MESSAGES = 8
CONDENSED_SUMMARY_CHARS = 300
THREAD_COUNT_CHARS = 50_000
CANVAS_TOKEN_TARGET = 2_000
TOOL_OBSERVATION_RESERVE_TOKENS = 6_000
