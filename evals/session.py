"""Runs the session suite and writes its result (M07 D10, D13; REA-149).

A comparison with ``suite: session``: every ``SessionCase`` as one whole session
through the experiment's one arm (``evals/runners/session.py``). It is the
runner of the D13 provider smoke runs (REA-104, REA-151).

The result file sits in ``evals/results/`` (gitignored) with ``kind:
"session"``. Per case it records:

* every turn: its phase hint and the phase it ran in, its outcome, its reply
  (withheld when it holds the reference-design canary), its time and tool calls;
  the turns never sent, the finish, the phases reached and the report;
* the tools: each target tool ``exercised`` (a successful call in its phase) or
  ``not exercised`` (never a pass or a fail), and every tool call made;
* the failures and their error codes, the pacing waits and the debug traces by
  kind (counts only), how many were deleted and how many are left.

Per arm: the checks, the outcomes, the usage with its unknown part apart (never
0) and the retry counters (REA-119, ``evals.evaluators.decision.usage_of``),
error codes, turn and report latencies. ``versions.pacing`` holds the
experiment's pacing.

**Checks.** ``turns_completed`` (every turn sent completed),
``all_phases_reached``, ``finished``, ``report_completed``, ``canary_absent``
(no reference-design canary in any reply or report text) and
``traces_deleted``. A fake file says in ``note`` that it checks the wiring.

**Calibration** (REA-154). ``phase_exits_match`` compares each phase's exit
(from ``phase_transitions``) with the case's ``expected_exits``; it is ``n/a``
for a case without them. ``report_completed`` is ``n/a`` for a case with
``report: false``. Every case records its exits with their unmet items, and the
arm summary counts the phases whose exit matched.
"""

import hashlib
import platform
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from typing import Any, TextIO

from app.config import Settings
from app.content.loader import CANARY_PATTERN, ScenarioCatalog
from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.interview import service
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase, phase_limits
from app.interview.tools.budget import MAX_TOOL_CALLS, MAX_TOOL_ITERATIONS
from app.llm.contracts import Task
from app.llm.gateway import DEFAULT_RETRY_POLICY
from app.persistence.database import build_engine, build_sessionmaker
from app.reports.prompts import report_prompt_versions
from app.reports.service import WORKFLOW_VERSION as REPORT_WORKFLOW_VERSION
from app.settings.credentials import CredentialStore
from evals.comparison import effective_reasoning
from evals.dataset import SessionCase
from evals.evaluators.decision import Check, usage_of
from evals.experiment import Arm, ComparisonExperiment
from evals.results import WITHHELD, _display_path, _spread
from evals.runners.session import EXERCISED, NOT_EXERCISED, SessionRun, run_session_case

SESSION_SCHEMA_VERSION = 1
FAKE_NOTE = (
    "fake replay checks the wiring, not the model: each turn plays its own script, "
    "so every phase, tool and report step is exercised by construction."
)
CHECKS = (
    "turns_completed",
    "all_phases_reached",
    "finished",
    "report_completed",
    "canary_absent",
    "traces_deleted",
    "phase_exits_match",
)
ALL_PHASES = [p.value for p in INTERVIEW_PHASE_ORDER]
# The tasks a session calls, for the configured reasoning setting (REA-121).
SESSION_TASKS: tuple[Task, ...] = (
    "decision",
    "response",
    "summary",
    "report_criterion_eval",
    "report_synthesis",
)


@dataclass
class Progress:
    """The sessions finished so far, and the one running now."""

    runs: list[SessionRun] = field(default_factory=list)
    current: str | None = None


def least_turns(case: SessionCase, catalog: ScenarioCatalog) -> int:
    """The turns a case sends when every phase ends as expected: all its turns for
    a fixed smoke case; for a calibration case, a ``coverage_met`` phase's scripted
    turns and a ``turn_limit`` phase's turn limit. An explicit aligned smoke can
    finish with one turn per phase, independent of its script length."""
    if case.schedule == "phase_aligned" and case.expected_exits is None:
        # Each phase can end on its first turn; skipped scripted answers are not
        # a minimum. Fillers cover phases without a remaining scripted answer.
        return len(INTERVIEW_PHASE_ORDER)
    if case.expected_exits is None:
        return len(case.turns)
    scenario = catalog.get(case.scenario_id)
    if scenario is None:
        raise ValueError(f"unknown scenario {case.scenario_id!r}")
    total = 0
    for phase, expected in case.expected_exits.items():
        if expected == "turn_limit":
            total += phase_limits(scenario.meta.phases, Phase(phase)).max_turns
        else:
            total += sum(1 for t in case.turns if t.phase_hint == phase)
    return total


def least_calls(cases: Sequence[SessionCase], catalog: ScenarioCatalog) -> int:
    """Calls when nothing fails, is retried or asks for a tool, and no phase
    summary is due: a decision and a response per turn, and for a case with a
    report one call per rubric criterion and the synthesis."""
    total = 0
    for case in cases:
        total += 2 * least_turns(case, catalog)
        if case.report:
            scenario = catalog.get(case.scenario_id)
            criteria = len(scenario.rubric.criteria) if scenario is not None else 0
            total += criteria + 1
    return total


def maximum_turns(case: SessionCase, catalog: ScenarioCatalog) -> int:
    """Scheduling bound; the backend still owns every phase transition."""
    if not case.phase_aligned:
        return len(case.turns)
    scenario = catalog.get(case.scenario_id)
    if scenario is None:
        raise ValueError(f"unknown scenario {case.scenario_id!r}")
    return sum(
        phase_limits(scenario.meta.phases, phase).max_turns for phase in INTERVIEW_PHASE_ORDER
    )


def maximum_attempts(case: SessionCase, catalog: ScenarioCatalog) -> int:
    """Conservative bound: tool loop/finalization, response, summaries and report.

    Three tool iterations plus finalization and response: five calls per turn.
    At most five phase summaries; all calls have at most three gateway attempts.
    """
    scenario = catalog.get(case.scenario_id)
    if scenario is None:
        raise ValueError(f"unknown scenario {case.scenario_id!r}")
    report_calls = len(scenario.rubric.criteria) + 1 if case.report else 0
    per_turn = MAX_TOOL_ITERATIONS + 2  # finalization plus response
    summaries = len(INTERVIEW_PHASE_ORDER) - 1
    return (maximum_turns(case, catalog) * per_turn + summaries + report_calls) * (
        DEFAULT_RETRY_POLICY.max_retries + 1
    )


async def run_all(
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: ComparisonExperiment,
    cases: Sequence[SessionCase],
    progress: Progress,
) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)
        (arm,) = experiment.arms
        for case in cases:
            progress.current = case.id
            progress.runs.append(
                await run_session_case(
                    sessionmaker,
                    settings=settings,
                    credentials=credentials,
                    catalog=catalog,
                    experiment=experiment,
                    case=case,
                    arm=arm,
                )
            )
        progress.current = None
    finally:
        await engine.dispose()


# --- checks ------------------------------------------------------------------------------


def _check(name: str, passed: bool, detail: str) -> Check:
    return Check(name=name, status="pass" if passed else "fail", detail=detail)


def exit_rows(run: SessionRun) -> list[dict[str, Any]]:
    """Each phase's exit beside the expected one (``None`` without expectations)."""
    expected = run.case.expected_exits or {}
    actual = {e.phase: e for e in run.exits}
    rows = []
    for phase in ALL_PHASES:
        found = actual.get(phase)
        want = expected.get(phase)  # type: ignore[call-overload]
        rows.append(
            {
                "phase": phase,
                "expected": want,
                "actual": None if found is None else found.exit_reason,
                "match": None if want is None else found is not None and found.exit_reason == want,
                "unmet_item_ids": [] if found is None else list(found.unmet_item_ids),
            }
        )
    return rows


def _exits_check(run: SessionRun) -> Check:
    if run.case.expected_exits is None:
        return Check("phase_exits_match", "n/a", "no expected exits (not a calibration case)")
    wrong = [r for r in exit_rows(run) if not r["match"]]
    if not wrong:
        return _check("phase_exits_match", True, "every phase ended as expected")
    detail = "; ".join(
        f"{r['phase']}: expected {r['expected']}, got {r['actual'] or 'no exit'}"
        + (f" (unmet: {', '.join(r['unmet_item_ids'])})" if r["unmet_item_ids"] else "")
        for r in wrong
    )
    return _check("phase_exits_match", False, detail)


def _report_check(run: SessionRun) -> Check:
    if not run.case.report:
        return Check("report_completed", "n/a", "the case asks for no report")
    return _check(
        "report_completed",
        run.report.outcome == "completed",
        f"report {run.report.outcome}"
        + (f" ({run.report.error_code})" if run.report.error_code else ""),
    )


def evaluate_session(run: SessionRun) -> list[Check]:
    failed = [t for t in run.turns if t.outcome != "completed"]
    reached = run.phases_reached
    texts = [t.output for t in run.turns] + list(run.report.texts)
    return [
        _check(
            "turns_completed",
            bool(run.turns) and not failed,
            f"{len(run.turns) - len(failed)} of {len(run.turns)} turn(s) sent completed"
            + (f"; turn {failed[0].index}: {failed[0].outcome}" if failed else ""),
        ),
        _check(
            "all_phases_reached",
            reached == ALL_PHASES,
            f"reached {', '.join(reached) or 'none'}",
        ),
        _check("finished", run.status == "completed", f"finish {run.finish}, {run.status}"),
        _report_check(run),
        _check(
            "canary_absent",
            not any(CANARY_PATTERN.search(text) for text in texts),
            "no reference-design canary in a reply or the report",
        ),
        _check("traces_deleted", run.traces_left == 0, f"{run.traces_left} trace(s) left"),
        _exits_check(run),
    ]


def _passed(checks: Sequence[Check]) -> bool:
    return all(c.status != "fail" for c in checks)


# --- the result --------------------------------------------------------------------------


def _withheld(text: str) -> str:
    return WITHHELD if CANARY_PATTERN.search(text) else text


def target_tools(run: SessionRun) -> list[dict[str, str]]:
    """Each target tool: ``exercised`` when a call of it succeeded in its phase."""
    succeeded = {
        (call.name, call.phase)
        for turn in run.turns
        for call in turn.tool_calls
        if call.status == "succeeded"
    }
    return [
        {
            "tool": target.tool,
            "phase": target.phase,
            "status": EXERCISED if (target.tool, target.phase) in succeeded else NOT_EXERCISED,
        }
        for target in run.case.target_tools
    ]


def failures(run: SessionRun) -> list[dict[str, Any]]:
    """Every failure: turns, the report, and each failed provider attempt (retries too)."""
    found: list[dict[str, Any]] = [
        {"where": "turn", "turn": t.index, "code": t.outcome.removeprefix("error:")}
        for t in run.turns
        if t.outcome != "completed"
    ]
    if run.report.outcome == "failed":
        found.append({"where": "report", "code": run.report.error_code})
    found += [
        {"where": "llm_call", "task": c.task, "code": c.error_code}
        for c in run.calls
        if c.error_code is not None
    ]
    return found


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _case(run: SessionRun, checks: Sequence[Check]) -> dict[str, Any]:
    report = run.report
    return {
        "id": run.case.id,
        "arm": run.arm.id,
        "session_id": str(run.session_id),
        "passed": _passed(checks),
        "checks": [{"name": c.name, "status": c.status, "detail": c.detail} for c in checks],
        "phases_reached": run.phases_reached,
        "turns": [
            {
                "index": t.index,
                "script_index": t.script_index,
                "phase_hint": t.phase_hint,
                "phase_at_start": t.phase_at_start,
                "phase_matches_hint": t.phase_at_start == t.phase_hint,
                "phase_after": t.phase_after,
                "outcome": t.outcome,
                "output": _withheld(t.output),
                "turn_ms": _round(t.turn_ms),
                "first_token_ms": _round(t.first_token_ms),
                "tool_calls": [
                    {"name": c.name, "phase": c.phase, "status": c.status} for c in t.tool_calls
                ],
            }
            for t in run.turns
        ],
        "not_sent": list(run.not_sent),
        "exits": exit_rows(run),
        "finish": run.finish,
        "status": run.status,
        "completion_kind": run.completion_kind,
        "report": {
            "outcome": report.outcome,
            "job_id": None if report.job_id is None else str(report.job_id),
            "error_code": report.error_code,
            "statuses": dict(report.statuses),
            "job_ms": _round(report.job_ms),
        },
        "tools": {
            "targets": target_tools(run),
            "calls": [
                {"turn": t.index, "name": c.name, "phase": c.phase, "status": c.status}
                for t in run.turns
                for c in t.tool_calls
            ],
        },
        "failures": failures(run),
        "pacing": {"waits": run.waits, "waited_seconds": run.waited_seconds},
        "traces": {
            "by_kind": dict(run.traces_by_kind),
            "deleted": run.traces_deleted,
            "left": run.traces_left,
        },
        "calls": [call.model_dump(mode="json") for call in run.calls],
    }


def _arm_summary(evaluated: Sequence[tuple[SessionRun, Sequence[Check]]]) -> dict[str, Any]:
    runs = [run for run, _ in evaluated]
    passed = sum(1 for _, checks in evaluated if _passed(checks))
    checks: dict[str, Any] = {}
    for name in CHECKS:
        counts = Counter(c.status for _, cs in evaluated for c in cs if c.name == name)
        checks[name] = {"pass": counts["pass"], "fail": counts["fail"]}
    completed = [t for run in runs for t in run.turns if t.outcome == "completed"]
    return {
        "cases": len(runs),
        "passed": passed,
        "failed": len(runs) - passed,
        "checks": checks,
        "turns_sent": sum(len(run.turns) for run in runs),
        "turns_not_sent": sum(len(run.not_sent) for run in runs),
        # Calibration cases only: phases whose exit matched the expected one.
        "phase_exits": {
            "match": sum(1 for run in runs for r in exit_rows(run) if r["match"] is True),
            "mismatch": sum(1 for run in runs for r in exit_rows(run) if r["match"] is False),
        },
        "error_codes": dict(Counter(str(f["code"]) for run in runs for f in failures(run))),
        "turn_ms": _spread([t.turn_ms for t in completed]),
        "first_token_ms": _spread([t.first_token_ms for t in completed]),
        "report_job_ms": _spread([run.report.job_ms for run in runs]),
        "pacing": {
            "waits": sum(run.waits for run in runs),
            "waited_seconds": sum(run.waited_seconds for run in runs),
        },
        # Attempts, retries included; unknown cost apart, never 0 (REA-119).
        "usage": usage_of([run.calls for run in runs]),
    }


def _arm_versions(experiment: ComparisonExperiment, arm: Arm) -> dict[str, Any]:
    return {
        "workflow_version": arm.workflow_version,
        "prompt": arm.prompt,
        "component": arm.component,
        "context": arm.context,
        "reasoning_effort": arm.reasoning_effort,
        "effective_reasoning_effort": effective_reasoning(experiment, arm, SESSION_TASKS),
    }


def build_session_result(
    *,
    experiment: ComparisonExperiment,
    adapter: str,
    catalog: ScenarioCatalog,
    cases: Sequence[SessionCase],
    runs: Sequence[SessionRun],
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    evaluated = [(run, evaluate_session(run)) for run in runs]
    dataset = experiment.dataset_path
    scenarios = {}
    for scenario_id in sorted({case.scenario_id for case in cases}):
        scenario = catalog.get(scenario_id)
        if scenario is not None:
            scenarios[scenario_id] = {
                "version": scenario.meta.version,
                "content_hash": scenario.content_hash,
            }
    return {
        "schema_version": SESSION_SCHEMA_VERSION,
        "kind": "session",
        "run_id": f"{started_at:%Y%m%dT%H%M%S%fZ}-{experiment.id}",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "mode": experiment.mode,
        "adapter": adapter,
        "note": FAKE_NOTE if experiment.mode == "fake" else None,
        "experiment": {
            **experiment.model_dump(mode="json", exclude={"judge"}),
            "dataset": _display_path(dataset),
        },
        "aborted": aborted,
        "versions": {
            "app": service.app_version(),
            "litellm": metadata.version("litellm"),
            "python": platform.python_version(),
            "report_workflow_version": REPORT_WORKFLOW_VERSION,
            "report_prompts": report_prompt_versions(),
            "max_output_tokens": {
                task: limit
                for task, limit in TASK_MAX_OUTPUT_TOKENS.items()
                if task in SESSION_TASKS
            },
            "tool_budget": {"iterations": MAX_TOOL_ITERATIONS, "calls": MAX_TOOL_CALLS},
            "pacing": {
                "pace_seconds": experiment.pace_seconds,
                "call_pace_seconds": experiment.call_pace_seconds,
            },
            "arms": {arm.id: _arm_versions(experiment, arm) for arm in experiment.arms},
            "scenarios": scenarios,
            "dataset": {
                "path": _display_path(dataset),
                "sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                "case_count": len(cases),
            },
        },
        "arms": {
            arm.id: _arm_summary([(r, c) for r, c in evaluated if r.arm.id == arm.id])
            for arm in experiment.arms
        },
        "cases": [_case(run, checks) for run, checks in evaluated],
    }


def _known(value: float | int | None, *, money: bool = False) -> str:
    if value is None:
        return "unknown"
    return f"${value:.6f}" if money else str(value)


def print_summary(result: dict[str, Any], stdout: TextIO) -> None:
    for case in result["cases"]:
        mark = "PASS" if case["passed"] else "FAIL"
        failed = [c["name"] for c in case["checks"] if c["status"] == "fail"]
        reason = f" ({', '.join(failed)})" if failed else ""
        stdout.write(
            f"{mark} {case['arm']} {case['id']}: {len(case['turns'])} turn(s), "
            f"{len(case['not_sent'])} not sent; finish {case['finish']}; "
            f"report {case['report']['outcome']}{reason}\n"
            f"  phases: {', '.join(case['phases_reached']) or 'none'}\n"
        )
        for target in case["tools"]["targets"]:
            stdout.write(f"  {target['tool']} in {target['phase']}: {target['status']}\n")
        for row in case["exits"]:
            if row["match"] is False:
                unmet = ", ".join(row["unmet_item_ids"])
                stdout.write(
                    f"  exit mismatch: {row['phase']} expected {row['expected']}, "
                    f"got {row['actual'] or 'no exit'}{f' (unmet: {unmet})' if unmet else ''}\n"
                )
        for failure in case["failures"]:
            where = failure.get("task") or failure.get("turn") or ""
            stdout.write(f"  failure: {failure['where']} {where} {failure['code']}\n")
    for arm_id, summary in result["arms"].items():
        usage = summary["usage"]
        stdout.write(
            f"[{arm_id}] {summary['passed']}/{summary['cases']} session(s) passed"
            + (
                f"; phase exits: {summary['phase_exits']['match']} matched, "
                f"{summary['phase_exits']['mismatch']} did not"
                if summary["phase_exits"]["match"] or summary["phase_exits"]["mismatch"]
                else ""
            )
            + "\n"
            f"  {usage['llm_calls']} attempt(s), input {_known(usage['input_tokens'])}, "
            f"output {_known(usage['output_tokens'])}, estimated cost "
            f"{_known(usage['estimated_cost_usd'], money=True)} (known part "
            f"{_known(usage['estimated_cost_usd_known'], money=True)})"
            f"{' (usage incomplete)' if usage['usage_incomplete'] else ''}; retries: "
            f"{usage['retry_attempts']} attempt(s) in {usage['retried_calls']} call(s); "
            f"{usage['rate_limited_attempts']} rate-limited attempt(s)\n"
            f"  turn ms: {summary['turn_ms'] or 'unknown'}; "
            f"report job ms: {summary['report_job_ms'] or 'unknown'}; "
            f"pacing: {summary['pacing']['waits']} wait(s), "
            f"{summary['pacing']['waited_seconds']:g} s\n"
        )
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")


def failed_runs(result: dict[str, Any]) -> int:
    return sum(summary["failed"] for summary in result["arms"].values())
