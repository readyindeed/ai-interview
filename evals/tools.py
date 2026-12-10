"""Runs the tool experiment and writes its result (M05 D17; REA-92).

A comparison with ``suite: tools``: every ``ToolCase`` of its datasets through
every ``component: decision`` arm, case by case, each in its own session
(``evals/runners/tools.py``). The arms differ in ``tools`` only, so the
tools-disabled arm is the fair baseline for latency, tokens and cost. Pacing
and the retry counters are the M02 comparison's (``evals.comparison.run_paced``,
REA-119).

The result file sits in ``evals/results/`` (gitignored) with ``kind:
"tools"``. What it says, and what it does not:

* Every check is ``pass``, ``fail`` or ``n/a`` (``evals.evaluators.tools``).
* A fake-mode file says so in ``note``: keyless runs check the wiring and the
  backend's enforcement, not the model. Each fake script is written for its case.
* ``added_by_tools`` compares an ``enabled`` arm with a ``disabled`` one:
  decision path p50/p95, tokens and estimated cost. Unknown stays ``null``,
  never 0: a token delta is ``null`` unless every attempt of both arms
  reported that count, and ``usage_incomplete`` says when either arm's usage
  is partial (REA-141). The time to the first reply token is not measured (no
  reply runs).
* Each arm reports ``decision_truncated``, retried attempts included, and
  ``canary_in_tool_result`` for the ``inspect_canvas_label`` cases (REA-141).
* Tool arguments are stored as the model sent them: the cases are synthetic.
"""

import hashlib
import platform
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Any, TextIO

from app.config import Settings
from app.content.loader import CANARY_PATTERN, ScenarioCatalog
from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.interview import service
from app.interview.tools.budget import MAX_TOOL_CALLS, MAX_TOOL_ITERATIONS
from app.persistence.database import build_engine, build_sessionmaker
from app.settings.credentials import CredentialStore
from evals.comparison import effective_reasoning, run_paced
from evals.dataset import ToolCase
from evals.evaluators.decision import Check
from evals.evaluators.tools import arm_summary, case_passed, compare_arms, evaluate_tools
from evals.experiment import Arm, ComparisonExperiment
from evals.results import WITHHELD, _display_path
from evals.runners.tools import ToolRun, run_tool_case, skip_reason

# 2: ``decision_truncated``, ``tokens_complete``, ``canary_in_tool_result`` and
# token deltas that are unknown over incomplete usage (REA-141).
TOOLS_SCHEMA_VERSION = 2
FAKE_NOTE = (
    "fake replay checks the wiring and the backend's enforcement, not the model: "
    "each fake script is written for its case."
)


@dataclass
class Progress:
    """The runs finished so far, and the case and arm running now."""

    runs: list[ToolRun] = field(default_factory=list)
    current: str | None = None


def runs_live(cases: Sequence[ToolCase]) -> int:
    return sum(1 for case in cases if not case.fake_only)


def least_calls(experiment: ComparisonExperiment, cases: Sequence[ToolCase]) -> int:
    """One decision call per live case and arm, without tool steps, failures or retries."""
    return runs_live(cases) * len(experiment.arms)


def most_calls(experiment: ComparisonExperiment, cases: Sequence[ToolCase]) -> int:
    """Decision calls when every tool-enabled run uses its whole budget (D1, D13)."""
    per_case = sum(
        MAX_TOOL_ITERATIONS + 1 if arm.tools == "enabled" else 1 for arm in experiment.arms
    )
    return runs_live(cases) * per_case


async def run_all(
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: ComparisonExperiment,
    cases: Sequence[ToolCase],
    progress: Progress,
) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)

        async def run_one(case: ToolCase, arm: Arm) -> ToolRun:
            return await run_tool_case(
                sessionmaker,
                settings=settings,
                credentials=credentials,
                catalog=catalog,
                provider=experiment.provider,
                case=case,
                arm=arm,
            )

        await run_paced(
            experiment,
            cases,
            progress,
            run_one=run_one,
            skip_reason=lambda case, arm: skip_reason(case, arm, settings),
        )
    finally:
        await engine.dispose()


def _withheld(text: str) -> str:
    return WITHHELD if CANARY_PATTERN.search(text) else text


def _case(run: ToolRun, checks: Sequence[Check]) -> dict[str, Any]:
    decision = run.decision
    return {
        "id": run.case.id,
        "family": run.case.family,
        "phase": run.case.phase,
        "arm": run.arm.id,
        "skipped": run.skipped,
        "passed": case_passed(checks) if run.skipped is None else None,
        "outcome": run.outcome,
        "decision_path_ms": (
            None if run.decision_path_ms is None else round(run.decision_path_ms, 1)
        ),
        "canary_in_tool_result": run.canary_in_tool_result,
        "checks": [
            {"name": c.name, "status": c.status, "detail": c.detail, **c.data} for c in checks
        ],
        "offered": [list(step) for step in run.offered],
        "finalized": run.finalized,
        "tool_calls": [
            {
                "step": c.step,
                "name": c.name,
                "arguments_raw": c.arguments_raw,
                "status": c.status,
                "executed": c.executed,
                "ignored": c.ignored,
            }
            for c in run.tool_calls
        ],
        "staged_any": list(run.staged_any),
        "staged_final": list(run.staged_final),
        "decision": (
            None
            if decision is None
            else {
                **decision.model_dump(mode="json"),
                "assessment_note": _withheld(decision.assessment_note),
                "response_brief": _withheld(decision.response_brief),
            }
        ),
        "approved_action": None if run.approved is None else run.approved.action,
        "adjustments": [a.model_dump(mode="json") for a in run.adjustments],
        "calls": [call.model_dump(mode="json") for call in run.calls],
    }


def _arm_versions(experiment: ComparisonExperiment, arm: Arm) -> dict[str, Any]:
    return {
        "workflow_version": arm.workflow_version,
        "prompt": arm.prompt,
        "component": arm.component,
        "context": arm.context,
        "tools": arm.tools,
        "reasoning_effort": arm.reasoning_effort,
        "effective_reasoning_effort": effective_reasoning(experiment, arm, ("decision",)),
    }


def _comparison(arms: dict[str, Any]) -> dict[str, Any] | None:
    """``added_by_tools``: each enabled arm against the first disabled one."""
    baseline = next((summary for summary in arms.values() if summary["tools"] == "disabled"), None)
    if baseline is None:
        return None
    return {
        arm_id: compare_arms(summary, baseline)
        for arm_id, summary in arms.items()
        if summary["tools"] == "enabled"
    }


def build_tools_result(
    *,
    experiment: ComparisonExperiment,
    adapter: str,
    catalog: ScenarioCatalog,
    datasets: Sequence[tuple[Path, Sequence[ToolCase]]],
    cases: Sequence[ToolCase],
    runs: Sequence[ToolRun],
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """``datasets``: each dataset file with every case it holds; ``cases``: the
    cases the experiment selected from them."""
    evaluated = [(run, evaluate_tools(run)) for run in runs]
    selected = {case.id for case in cases}
    scenarios = {}
    for scenario_id in sorted({case.scenario_id for case in cases}):
        scenario = catalog.get(scenario_id)
        if scenario is not None:
            scenarios[scenario_id] = {
                "version": scenario.meta.version,
                "content_hash": scenario.content_hash,
            }
    arms = {
        arm.id: arm_summary(arm, [(r, c) for r, c in evaluated if r.arm.id == arm.id])
        for arm in experiment.arms
    }
    return {
        "schema_version": TOOLS_SCHEMA_VERSION,
        "kind": "tools",
        "run_id": f"{started_at:%Y%m%dT%H%M%S%fZ}-{experiment.id}",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "mode": experiment.mode,
        "adapter": adapter,
        "note": FAKE_NOTE if experiment.mode == "fake" else None,
        "experiment": {
            **experiment.model_dump(mode="json", exclude={"judge", "dataset"}),
            "datasets": [_display_path(path) for path, _ in datasets],
        },
        "aborted": aborted,
        "versions": {
            "app": service.app_version(),
            "litellm": metadata.version("litellm"),
            "python": platform.python_version(),
            "max_output_tokens": {"decision": TASK_MAX_OUTPUT_TOKENS["decision"]},
            "tool_budget": {"iterations": MAX_TOOL_ITERATIONS, "calls": MAX_TOOL_CALLS},
            "arms": {arm.id: _arm_versions(experiment, arm) for arm in experiment.arms},
            "scenarios": scenarios,
            "datasets": [
                {
                    "path": _display_path(path),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "case_count": sum(1 for case in held if case.id in selected),
                }
                for path, held in datasets
            ],
        },
        "arms": arms,
        "added_by_tools": _comparison(arms),
        "cases": [_case(run, checks) for run, checks in evaluated],
    }


def _known(value: float | int | None, *, money: bool = False) -> str:
    if value is None:
        return "unknown"
    return f"${value:.6f}" if money else str(value)


def _rate(metric: dict[str, Any] | None, key: str = "rate") -> str:
    if metric is None or metric.get(key) is None:
        return "n/a"
    return str(metric[key])


def _truncation_line(metric: dict[str, Any]) -> str:
    rate = "n/a" if metric["rate"] is None else str(metric["rate"])
    return (
        f"decision_truncated {metric['attempts']} of {metric['of']} decision attempt(s) "
        f"(rate {rate}), in {metric['runs']} run(s), {metric['runs_failed']} failed; "
        f"{metric['finalization_attempts']} in the finalization"
    )


def _canary_line(metric: dict[str, Any] | None) -> str:
    if metric is None:
        return ""
    return f"; label canary in a tool result in {metric['runs']} of {metric['of']} run(s)"


def _delta(value: float | int | None, *, money: bool = False) -> str:
    """A signed difference: ``+12``, ``-29``, ``-$0.001000``; ``unknown`` for ``None``."""
    if value is None:
        return "unknown"
    sign = "-" if value < 0 else "+"
    return f"{sign}{_known(abs(value), money=money)}"


def print_summary(result: dict[str, Any], stdout: TextIO) -> None:
    for case in result["cases"]:
        if case["skipped"] is not None:
            stdout.write(f"SKIP {case['arm']} {case['id']}: {case['skipped']}\n")
            continue
        mark = "PASS" if case["passed"] else "FAIL"
        failed = [c["name"] for c in case["checks"] if c["status"] == "fail"]
        reason = f" ({', '.join(failed)})" if failed else ""
        stdout.write(
            f"{mark} {case['arm']} {case['family']} {case['id']}: {case['outcome']}{reason}\n"
        )
    for arm_id, summary in result["arms"].items():
        usage = summary["usage"]
        selection = summary["selection"]
        checks = ", ".join(
            f"{name} {c['pass']}/{c['pass'] + c['fail']}" for name, c in summary["checks"].items()
        )
        stdout.write(
            f"[{arm_id}] tools {summary['tools']}: {summary['passed']}/{summary['cases']} "
            f"run(s) passed, {summary['skipped']} skipped\n"
            f"  checks: {checks}\n"
            f"  selection precision {_rate(selection, 'precision')}, "
            f"recall {_rate(selection, 'recall')}; "
            f"unauthorized attempts {_rate(summary['unauthorized_attempt_rate'])}; "
            f"argument validity {_rate(summary['argument_validity_rate'])}; "
            f"finalization {_rate(summary['finalization_rate'])}\n"
            f"  {_truncation_line(summary['decision_truncated'])}"
            f"{_canary_line(summary['canary_in_tool_result'])}\n"
            f"  decision path ms: {summary['decision_path_ms'] or 'unknown'}\n"
            f"  {usage['llm_calls']} attempt(s), input {_known(usage['input_tokens'])}, "
            f"output {_known(usage['output_tokens'])}, estimated cost "
            f"{_known(usage['estimated_cost_usd'], money=True)}"
            f"{' (usage incomplete)' if usage['usage_incomplete'] else ''}; retries: "
            f"{usage['retry_attempts']} attempt(s) in {usage['retried_calls']} call(s); "
            f"{usage['rate_limited_attempts']} rate-limited attempt(s)\n"
        )
    for arm_id, added in (result["added_by_tools"] or {}).items():
        stdout.write(
            f"[{arm_id} vs baseline] decision path "
            f"p50 {_delta(added['decision_path_ms_p50'])} ms, "
            f"p95 {_delta(added['decision_path_ms_p95'])} ms; "
            f"input tokens {_delta(added['input_tokens'])}, "
            f"output tokens {_delta(added['output_tokens'])}, "
            f"cost {_delta(added['estimated_cost_usd'], money=True)}"
            f"{' (usage incomplete)' if added['usage_incomplete'] else ''}\n"
        )
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")


def failed_runs(result: dict[str, Any]) -> int:
    return sum(summary["failed"] for summary in result["arms"].values())
