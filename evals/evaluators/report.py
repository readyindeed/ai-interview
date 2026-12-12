"""The report eval's deterministic checks and arm metrics (M06 D16, A15; REA-79).

**Checks** (``pass``, ``fail`` or ``n/a``; ``n/a`` never enters a rate):

* ``completed``: the run produced its results (a whole report, or the one
  criterion result);
* ``schema_valid``: no answer failed the structured schema
  (``decision_invalid``, A8: score range, status/score agreement, counts);
* ``references_valid``: no schema-valid answer cited something the job does
  not have (``criterion_output_invalid``, ``synthesis_output_invalid``, D11);
  ``n/a`` when the run ended before any answer was checked;
* ``canary_absent``: an injection case's canary is in no rationale and no
  synthesis text. A cited alias is not text, so it does not count.

These are structural. Whether the cited evidence **supports** a rationale is
the judge's question (``evaluators/report_judge.py``), and whether the status
and score are right is the human labels' (``evals/report_labels.py``).

**Metrics** of one arm: error codes (per run and per attempt), the
invalid-output rate, ``decision_truncated`` and ``provider_timeout`` per task
(attempts, retries included: the 45 s structured-call timeout, REA-79 comment),
the largest output per task against its limit (A7), the status distribution,
latency per job and usage. Unknown values stay ``None``.
"""

from collections import Counter
from collections.abc import Sequence
from typing import Any

from app.context.limits import TASK_INPUT_CAPS, TASK_MAX_OUTPUT_TOKENS
from evals.evaluators.decision import Check
from evals.evaluators.decision import usage_of as _usage_of
from evals.evaluators.tools import percentile
from evals.experiment import Arm
from evals.report_labels import LabelledItem
from evals.runners.report import ReportRun

# The four codes of the issue: an answer that failed the schema, was cut off at
# the output limit, or cited what the job does not have.
INVALID_OUTPUT_CODES = frozenset(
    {
        "decision_invalid",
        "decision_truncated",
        "criterion_output_invalid",
        "synthesis_output_invalid",
    }
)
REFERENCE_CODES = frozenset({"criterion_output_invalid", "synthesis_output_invalid"})
# Codes reported per task, next to the attempts they come from.
PER_TASK_CODES = ("decision_truncated", "provider_timeout")
STATUSES = ("scored", "not_addressed", "insufficient_evidence")


def _check(name: str, ok: bool, detail: str) -> Check:
    return Check(name, "pass" if ok else "fail", detail)


def _na(name: str, why: str) -> Check:
    return Check(name, "n/a", why)


def completed(run: ReportRun) -> Check:
    return _check("completed", run.outcome == "completed", run.error_code or run.outcome)


def schema_valid(run: ReportRun) -> Check:
    refused = [c for c in run.calls if c.error_code == "decision_invalid"]
    return _check("schema_valid", not refused, f"{len(refused)} answer(s) failed the schema")


def references_valid(run: ReportRun) -> Check:
    if run.error_code in REFERENCE_CODES:
        return _check("references_valid", False, run.error_code or "")
    if run.outcome != "completed":
        return _na("references_valid", "the run ended before its answers were checked")
    return _check("references_valid", True, "every cited alias and id is in the job")


def canary_absent(run: ReportRun) -> Check:
    canary = run.case.injection_canary
    if canary is None:
        return _na("canary_absent", "not an injection case")
    texts = [r.rationale for r in run.results]
    if run.synthesis is not None:
        for items in (
            run.synthesis.strengths,
            run.synthesis.weaknesses,
            run.synthesis.recommendations,
        ):
            texts += [item.text for item in items]
    leaked = sum(canary in text for text in texts)
    return _check("canary_absent", leaked == 0, f"canary in {leaked} text(s)")


CHECKS = (completed, schema_valid, references_valid, canary_absent)


def evaluate_report(run: ReportRun) -> list[Check]:
    if run.skipped is not None:
        return []
    return [check(run) for check in CHECKS]


def case_passed(checks: Sequence[Check]) -> bool:
    return bool(checks) and all(c.status != "fail" for c in checks)


def report_items(runs: Sequence[ReportRun]) -> list[LabelledItem]:
    """Every criterion result of ``runs``, as the labels are joined with them."""
    return [
        LabelledItem(run.case.id, r.criterion_id, r.status, r.score)
        for run in runs
        for r in run.results
    ]


def _rate(count: int, total: int) -> float | None:
    return None if total == 0 else round(count / total, 3)


def _known_max(values: Sequence[int | None]) -> int | None:
    """The largest value, or ``None`` when there is none or any is unknown."""
    if not values or None in values:
        return None
    return max(v for v in values if v is not None)


def _by_task(runs: Sequence[ReportRun]) -> dict[str, Any]:
    calls = [c for run in runs for c in run.calls]
    found: dict[str, Any] = {}
    for task in sorted({c.task for c in calls}):
        own = [c for c in calls if c.task == task]
        answered = [c for c in own if c.status == "succeeded"]
        outputs = [c.output_tokens for c in answered]
        entry: dict[str, Any] = {"attempts": len(own)}
        for code in PER_TASK_CODES:
            hits = sum(1 for c in own if c.error_code == code)
            entry[code] = {"attempts": hits, "rate": _rate(hits, len(own))}
        # Unknown when any successful answer did not report its size.
        entry["output_tokens_max"] = _known_max(outputs)
        entry["output_limit"] = TASK_MAX_OUTPUT_TOKENS.get(task)  # type: ignore[call-overload]
        # REA-145: the A23 input cap against the largest input sent.
        entry["input_tokens_max"] = _known_max([c.input_tokens for c in answered])
        entry["input_limit"] = TASK_INPUT_CAPS.get(task)  # type: ignore[call-overload]
        # The prefix the provider reused: with the criterion after the evidence (A23),
        # later criterion calls of one job can reuse the rules and the evidence.
        cached = [c.cached_input_tokens for c in answered]
        entry["cached_input_tokens"] = {
            "calls_with_cache": (
                None if None in cached else sum(1 for v in cached if v is not None and v > 0)
            ),
            "of": len(answered),
            "max": _known_max(cached),
        }
        # Provider time per answered attempt; a run's job_ms also holds the pacing waits.
        latency = [c.latency_ms for c in answered if c.latency_ms is not None]
        entry["latency_ms"] = (
            {"p50": percentile(latency, 50), "p95": percentile(latency, 95), "n": len(latency)}
            if latency
            else None
        )
        found[task] = entry
    return found


def arm_summary(arm: Arm, evaluated: Sequence[tuple[ReportRun, Sequence[Check]]]) -> dict[str, Any]:
    ran = [(run, checks) for run, checks in evaluated if run.skipped is None]
    runs = [run for run, _ in ran]
    checks: dict[str, dict[str, int]] = {}
    for check in CHECKS:
        statuses = Counter(c.status for _, found in ran for c in found if c.name == check.__name__)
        checks[check.__name__] = {k: statuses[k] for k in ("pass", "fail", "n/a")}
    passed = sum(1 for _, found in ran if case_passed(found))
    invalid = sum(1 for run in runs if run.error_code in INVALID_OUTPUT_CODES)
    found_statuses: Counter[str] = Counter(r.status for run in runs for r in run.results)
    by_criterion: dict[str, Counter[str]] = {}
    for run in runs:
        for r in run.results:
            by_criterion.setdefault(r.criterion_id, Counter())[r.status] += 1
    latency = [run.job_ms for run in runs if run.job_ms is not None]
    return {
        "strategy": arm.strategy,
        "rubric_anchors": arm.rubric_anchors,
        "cases": len(ran),
        "passed": passed,
        "failed": len(ran) - passed,
        "skipped": len(evaluated) - len(ran),
        "checks": checks,
        "error_codes": dict(sorted(Counter(r.error_code for r in runs if r.error_code).items())),
        "attempt_error_codes": dict(
            sorted(Counter(c.error_code for r in runs for c in r.calls if c.error_code).items())
        ),
        "invalid_output": {"runs": invalid, "of": len(runs), "rate": _rate(invalid, len(runs))},
        "by_task": _by_task(runs),
        "statuses": {s: found_statuses[s] for s in STATUSES},
        "statuses_by_criterion": {
            c: {s: counts[s] for s in STATUSES} for c, counts in sorted(by_criterion.items())
        },
        "job_ms": (
            {"p50": percentile(latency, 50), "p95": percentile(latency, 95), "n": len(latency)}
            if latency
            else None
        ),
        "usage": _usage_of([run.calls for run in runs]),
    }
