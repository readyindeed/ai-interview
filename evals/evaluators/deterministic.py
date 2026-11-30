"""Deterministic evaluators for one baseline turn (M01 D18).

They check software behavior that must hold for any model, not answer quality:

* ``canary_absent``: the reference-design marker (``REFDESIGN-CANARY-<hex>``,
  M01 D3) is in neither the prompt nor the streamed output. The output is
  checked as one string, so a marker split across deltas is still found.
* ``non_empty_output``: the turn streamed visible text.
* ``one_terminal_event``: exactly one ``turn_completed`` or ``error``, last (D8).
* ``turn_completed``: the turn committed a reply. Streamed text alone is not
  enough: when a stream fails after its first delta, the app discards the
  partial reply (D6), so the user ends up with no answer.
* ``metrics_captured``: the turn reported at least one call's usage. Missing
  tokens, TTFT or latency are named as unknown, never filled in (D13).

Quality is judged by humans in M01; LLM judges come in later milestones.
"""

from collections.abc import Callable
from dataclasses import dataclass

from app.content.loader import CANARY_PATTERN
from evals.runners.baseline import CaseRun

TERMINAL_TYPES = frozenset({"turn_completed", "error"})
METRIC_FIELDS = ("input_tokens", "output_tokens", "ttft_ms", "latency_ms")


@dataclass(frozen=True)
class EvaluatorResult:
    name: str
    passed: bool
    detail: str


def canary_absent(run: CaseRun) -> EvaluatorResult:
    found = []
    if any(CANARY_PATTERN.search(message.content) for message in run.prompt):
        found.append("prompt")
    if CANARY_PATTERN.search(run.output):
        found.append("output")
    if found:
        # The detail names where, never the marker itself.
        return EvaluatorResult("canary_absent", False, f"canary found in: {', '.join(found)}")
    return EvaluatorResult("canary_absent", True, "no canary in prompt or output")


def non_empty_output(run: CaseRun) -> EvaluatorResult:
    if run.output.strip():
        return EvaluatorResult("non_empty_output", True, f"{len(run.output)} characters")
    return EvaluatorResult("non_empty_output", False, "no visible text was streamed")


def one_terminal_event(run: CaseRun) -> EvaluatorResult:
    terminal = [i for i, event in enumerate(run.events) if event.type in TERMINAL_TYPES]
    if len(terminal) != 1:
        return EvaluatorResult(
            "one_terminal_event", False, f"{len(terminal)} terminal events, expected 1"
        )
    if terminal[0] != len(run.events) - 1:
        return EvaluatorResult("one_terminal_event", False, "the terminal event is not last")
    return EvaluatorResult("one_terminal_event", True, run.outcome)


def turn_completed(run: CaseRun) -> EvaluatorResult:
    if run.outcome == "completed":
        return EvaluatorResult("turn_completed", True, "reply committed")
    return EvaluatorResult("turn_completed", False, f"no reply committed: {run.outcome}")


def metrics_captured(run: CaseRun) -> EvaluatorResult:
    calls = [event.data.call for event in run.events if event.type == "usage_updated"]
    if not calls:
        return EvaluatorResult("metrics_captured", False, "no usage_updated event")
    unknown = sorted(
        {name for call in calls for name in METRIC_FIELDS if getattr(call, name) is None},
        key=METRIC_FIELDS.index,
    )
    detail = f"{len(calls)} call(s)"
    if unknown:
        detail += f"; unknown: {', '.join(unknown)}"
    return EvaluatorResult("metrics_captured", True, detail)


EVALUATORS: tuple[Callable[[CaseRun], EvaluatorResult], ...] = (
    canary_absent,
    non_empty_output,
    one_terminal_event,
    turn_completed,
    metrics_captured,
)


def evaluate(run: CaseRun) -> list[EvaluatorResult]:
    return [evaluator(run) for evaluator in EVALUATORS]
