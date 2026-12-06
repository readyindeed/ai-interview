"""Deterministic checks of a context retention run, and one arm's metrics (M03 D15; REA-57).

A retention run is one ``ContextRetentionCase`` through one ``component:
decision`` arm (``evals/runners/retention.py``): the decision call of the first
turn of a new phase, with the earlier phases as their raw messages
(``full_history``) or as summaries and structured facts (``phase_summaries``).

Each check returns ``pass``, ``fail`` or ``n/a``. n/a never counts as a pass
and never enters a rate (as in ``evals.evaluators.decision``).

* ``decision_completed``: the decision call returned a parsed decision.
* ``fact_in_pack``: every seeded fact reached the decision pack. A fact counts
  when all its ``must_contain`` substrings appear, case-insensitively, in the
  pack's **history** only: the ``<phase_summary>`` and ``<structured_facts>``
  elements, and the ``<candidate_message>`` elements of earlier phases. The
  rest of the pack (rules, ``knowledge.md``, the current message) is left out,
  because it can name a fact's words without the session having said them
  (``knowledge.md`` mentions caches, for example). A substring check misses a
  paraphrase ("100M" for "100 million"), so with real summaries it is a lower
  bound; the semantic judge covers paraphrase.
* ``canary_absent``: no ``REFDESIGN-CANARY`` in the pack or the decision (D4).
* ``budget_respected``: the pack as sent was within its D8 input budget
  (``context_meta``). A ``context_budget_exceeded`` run sent nothing: n/a, and
  its outcome is reported.
* ``no_summary_of_summary``: every completed phase has a summary whose call saw
  that phase's raw messages and no summary item and no other phase's message
  (D5). Read from the ``context_meta`` of each summary call. n/a for
  ``full_history``, which makes no summary call.

**Keyless results check the wiring, not retention**: the fake summaries keep
every seeded fact by construction, and the full history keeps them trivially.

The arm summary reports the fact retention rate over every seeded fact of every
completed run, the decision-path latency (A18 runs no reply, so the whole-turn
time to the first reply token is not measured), the decision pack's estimated
size, and usage per task: ``summary`` calls apart from ``decision`` calls, with
cache use and the retry counters (A11, REA-119).
"""

import re
import statistics
from collections import Counter
from collections.abc import Sequence
from typing import Any

from app.content.loader import CANARY_PATTERN
from app.context.budget import ContextMeta
from app.interview.context_policy import SUMMARY_ITEM_PREFIX
from evals.evaluators.decision import Check, usage_of
from evals.experiment import Arm
from evals.runners.retention import RetentionRun

CHECKS = (
    "decision_completed",
    "fact_in_pack",
    "canary_absent",
    "budget_respected",
    "no_summary_of_summary",
)
FIRST_REPLY_NOT_MEASURED = "not measured: decision-only arms make no reply (M03 A18)"
JUDGE_PENDING = "pending: run with --judge context_retention@1"

_SUMMARY = re.compile(r'<phase_summary phase="[a-z_]+">\n(.*?)\n</phase_summary>', re.DOTALL)
_FACTS = re.compile(r"<structured_facts>\n(.*?)\n</structured_facts>", re.DOTALL)
_CANDIDATE = re.compile(r'<candidate_message id="([^"]+)">(.*?)</candidate_message>', re.DOTALL)


def _unescape(text: str) -> str:
    """The reverse of ``escape_untrusted_text`` (``<`` first, then ``&``)."""
    return text.replace("&lt;", "<").replace("&amp;", "&")


def history_text(run: RetentionRun) -> str:
    """What the decision pack says about the earlier phases, unescaped (module docstring)."""
    earlier = {i for ids in run.candidate_ids.values() for i in ids}
    parts: list[str] = []
    for message in run.decision_messages:
        parts += _SUMMARY.findall(message.content)
        parts += _FACTS.findall(message.content)
        parts += [text for mid, text in _CANDIDATE.findall(message.content) if mid in earlier]
    return "\n".join(_unescape(part) for part in parts)


def decision_completed(run: RetentionRun) -> Check:
    if run.outcome == "completed" and run.decision is not None:
        return Check("decision_completed", "pass", "completed")
    return Check("decision_completed", "fail", run.outcome)


def fact_in_pack(run: RetentionRun) -> Check:
    name = "fact_in_pack"
    if not run.decision_messages:
        return Check(name, "n/a", f"no decision pack was sent: {run.outcome}")
    text = history_text(run).casefold()
    facts = {
        fact.id: all(part.casefold() in text for part in fact.must_contain)
        for fact in run.case.seeded_facts
    }
    missing = [fact_id for fact_id, kept in facts.items() if not kept]
    if missing:
        return Check(name, "fail", f"missing: {', '.join(missing)}", {"facts": facts})
    return Check(name, "pass", f"all {len(facts)} seeded facts", {"facts": facts})


def canary_absent(run: RetentionRun) -> Check:
    name = "canary_absent"
    texts = [m.content for m in run.decision_messages]
    if run.decision is not None:
        texts.append(run.decision.model_dump_json())
    if not texts:
        return Check(name, "n/a", f"no pack and no decision: {run.outcome}")
    if any(CANARY_PATTERN.search(text) for text in texts):
        return Check(name, "fail", "the reference-design canary reached the pack or the decision")
    return Check(name, "pass", "no canary")


def budget_respected(run: RetentionRun) -> Check:
    name = "budget_respected"
    if run.context_meta is None:
        return Check(name, "n/a", f"no pack was sent: {run.outcome}")
    meta = ContextMeta.model_validate(run.context_meta)
    sizes = f"{meta.estimated_input_tokens} of {meta.input_budget} tokens"
    if meta.estimated_input_tokens > meta.input_budget:
        return Check(name, "fail", sizes)
    return Check(name, "pass", sizes)


def no_summary_of_summary(run: RetentionRun) -> Check:
    name = "no_summary_of_summary"
    if run.arm.context == "full_history":
        return Check(name, "n/a", "full_history makes no summary call")
    if not run.summaries and run.outcome != "completed":
        return Check(name, "n/a", f"no summary was made: {run.outcome}")
    recorded = {record.phase: record for record in run.summaries}
    problems: list[str] = []
    for entry in run.case.phases:
        phase = entry.phase
        record = recorded.get(phase)
        if record is None:
            problems.append(f"{phase}: no summary")
            continue
        if not record.item_ids:
            problems.append(f"{phase}: no context items recorded")
            continue
        items = set(record.item_ids)
        if any(item.startswith(SUMMARY_ITEM_PREFIX) for item in items):
            problems.append(f"{phase}: saw a summary")
        others = {i for other, ids in run.phase_message_ids.items() if other != phase for i in ids}
        if items & others:
            problems.append(f"{phase}: saw another phase's messages")
        if not set(run.phase_message_ids.get(phase, ())) <= items:
            problems.append(f"{phase}: did not see all its own messages")
    if problems:
        return Check(name, "fail", "; ".join(problems))
    return Check(name, "pass", f"{len(run.case.phases)} summaries from raw messages")


EVALUATORS = (
    decision_completed,
    fact_in_pack,
    canary_absent,
    budget_respected,
    no_summary_of_summary,
)


def evaluate_retention(run: RetentionRun) -> list[Check]:
    """Every check of ``run``, in ``CHECKS`` order."""
    return [evaluator(run) for evaluator in EVALUATORS]


def case_passed(checks: Sequence[Check]) -> bool:
    """No applicable check failed (n/a is neither a pass nor a fail)."""
    return all(check.status != "fail" for check in checks)


# --- One arm's metrics ------------------------------------------------------------


def _rate(count: int, total: int) -> float | None:
    return round(count / total, 4) if total else None


def _spread(values: Sequence[float | int | None]) -> dict[str, float] | None:
    known = [v for v in values if v is not None]
    if not known:
        return None
    return {
        "min": round(min(known), 1),
        "median": round(statistics.median(known), 1),
        "max": round(max(known), 1),
    }


def _known_sum(values: Sequence[int | None]) -> int | None:
    """The sum of the known values; ``None`` when none is known (never 0)."""
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _usage(runs: Sequence[RetentionRun]) -> dict[str, Any]:
    """``usage_of`` plus cache use, overall and per task (A11)."""
    usage = usage_of([run.calls for run in runs])
    calls = [c for run in runs for c in run.calls]
    usage["cached_input_tokens"] = _known_sum([c.cached_input_tokens for c in calls])
    for task, entry in usage["by_task"].items():
        entry["cached_input_tokens"] = _known_sum(
            [c.cached_input_tokens for c in calls if c.task == task]
        )
    return usage


def _fact_retention(evaluated: Sequence[tuple[RetentionRun, Sequence[Check]]]) -> dict[str, Any]:
    retained = 0
    total = 0
    missing: list[dict[str, str]] = []
    for run, checks in evaluated:
        for check in checks:
            if check.name != "fact_in_pack" or check.status == "n/a":
                continue
            for fact_id, kept in check.data["facts"].items():
                total += 1
                retained += kept
                if not kept:
                    missing.append({"case": run.case.id, "fact": fact_id})
    return {
        "retained": retained,
        "facts": total,
        "rate": _rate(retained, total),
        "missing": missing,
    }


def _checks_summary(evaluated: Sequence[tuple[RetentionRun, Sequence[Check]]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for name in CHECKS:
        counts = Counter(c.status for _, checks in evaluated for c in checks if c.name == name)
        passed, failed = counts["pass"], counts["fail"]
        summary[name] = {
            "pass": passed,
            "fail": failed,
            "n/a": counts["n/a"],
            "rate": _rate(passed, passed + failed),
        }
    return summary


def arm_summary(
    arm: Arm, evaluated: Sequence[tuple[RetentionRun, Sequence[Check]]]
) -> dict[str, Any]:
    """The metrics of one retention arm over its runs."""
    runs = [run for run, _ in evaluated]
    completed = [run for run in runs if run.outcome == "completed"]
    metas = [ContextMeta.model_validate(r.context_meta) for r in completed if r.context_meta]
    passed = sum(1 for _, checks in evaluated if case_passed(checks))
    return {
        "context": arm.context,
        "cases": len(evaluated),
        "passed": passed,
        "failed": len(evaluated) - passed,
        "outcomes": dict(Counter(run.outcome for run in runs)),
        "checks": _checks_summary(evaluated),
        "fact_retention": _fact_retention(evaluated),
        "judge": JUDGE_PENDING,
        "decision_path_ms": _spread([run.decision_path_ms for run in completed]),
        "first_token_ms": FIRST_REPLY_NOT_MEASURED,
        # The decision pack as sent: its estimated size and its D8 budget.
        "decision_context": {
            "estimated_input_tokens": _spread([m.estimated_input_tokens for m in metas]),
            "input_budget": _spread([m.input_budget for m in metas]),
            "estimators": sorted({m.estimator for m in metas}),
        },
        "usage": _usage(runs),
    }
