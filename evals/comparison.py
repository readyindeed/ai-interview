"""Runs a comparison experiment and writes its result (M02 D15, REA-45).

Every case runs through every arm, case by case (so the arms of one case run
close together in time), each in its own session. The result file sits next to
the M01 ones in ``evals/results/`` (gitignored), with ``kind: "comparison"``.

What the file says, and what it does not:

* Every check is ``pass``, ``fail`` or ``n/a``; n/a stays out of the rates
  (``evals.evaluators.decision``).
* The judge metrics are ``pending`` until a live judge is connected and an
  approved paid run happens. Nothing is estimated.
* A fake-mode file says so in ``note``: fake replay checks the runner, the
  guards and the evaluators, not model quality.
* Unknown usage or cost stays ``null``, never 0 (M01 D13).
* A reply or decision text that contains the reference-design canary is withheld.
* Retries and rate limits are counted per arm and per task (REA-119):
  ``retry_attempts``, ``retried_calls`` and ``rate_limited_attempts`` in
  ``usage``. ``llm_calls`` counts attempts, retries included.

**Pacing** (REA-119). A live experiment may set ``pace_seconds``: the runner
then waits that long before each run, except before the first run that calls
the provider. A skipped run is not waited for, and a run that made no attempt
is not waited after. It is a fixed wait, not a rate limiter: it spaces out the
runs, while the two calls inside a decision-first turn and the gateway's own
retries (M01 D10, unchanged) keep their timing. Runs stay one after another,
case by case.
"""

import asyncio
import hashlib
import platform
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from typing import Any

from app.config import Settings
from app.content.loader import CANARY_PATTERN, ScenarioCatalog
from app.interview import service
from app.interview.workflow.turn_graph import MAX_OUTPUT_TOKENS
from app.llm.contracts import Task
from app.persistence.database import build_engine, build_sessionmaker
from app.settings.credentials import CredentialStore
from evals.dataset import DecisionCase
from evals.evaluators.decision import Check, arm_summary, case_passed, evaluate_decision
from evals.experiment import Arm, ComparisonExperiment
from evals.results import WITHHELD, _display_path
from evals.runners import decision as runner
from evals.runners.decision import DecisionRun

COMPARISON_SCHEMA_VERSION = 1
FAKE_NOTE = (
    "fake replay: each case plays its fake decision and one synthetic reply. It checks "
    "the runner, the guards and the evaluators, not model quality."
)


@dataclass
class Progress:
    """The runs finished so far, and the case and arm running now."""

    runs: list[DecisionRun] = field(default_factory=list)
    current: str | None = None


type RunOne = Callable[[DecisionCase, Arm], Awaitable[DecisionRun]]
type SkipReason = Callable[[DecisionCase, Arm], str | None]
type Sleep = Callable[[float], Awaitable[None]]


async def run_all(
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: ComparisonExperiment,
    cases: Sequence[DecisionCase],
    progress: Progress,
) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)

        async def run_one(case: DecisionCase, arm: Arm) -> DecisionRun:
            return await runner.run_case(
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
            skip_reason=lambda case, arm: runner.skip_reason(case, arm, settings),
        )
    finally:
        await engine.dispose()


async def run_paced(
    experiment: ComparisonExperiment,
    cases: Sequence[DecisionCase],
    progress: Progress,
    *,
    run_one: RunOne,
    skip_reason: SkipReason,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """Every case through every arm, case by case, with the experiment's pacing.

    Waits ``pace_seconds`` before a run that will call the provider when the
    previous such run made at least one attempt (module docstring). ``run_one``,
    ``skip_reason`` and ``sleep`` are parameters so that tests need no database,
    provider or real clock.
    """
    called = False
    for case in cases:
        for arm in experiment.arms:
            progress.current = f"{case.id}:{arm.id}"
            runs = skip_reason(case, arm) is None
            if runs and called and experiment.pace_seconds:
                await sleep(experiment.pace_seconds)
            run = await run_one(case, arm)
            progress.runs.append(run)
            if runs:
                called = bool(run.calls)
    progress.current = None


def _withheld(text: str) -> str:
    return WITHHELD if CANARY_PATTERN.search(text) else text


def _case(run: DecisionRun, checks: Sequence[Check]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": run.case.id,
        "category": run.case.category,
        "arm": run.arm.id,
        "skipped": run.skipped,
    }
    if run.skipped is not None:
        return entry
    transition = run.transition
    entry.update(
        {
            "passed": case_passed(checks),
            "outcome": run.outcome,
            "first_token_ms": (
                None if run.first_token_ms is None else round(run.first_token_ms, 1)
            ),
            "output": _withheld(run.output),
            "checks": [
                {"name": c.name, "status": c.status, "detail": c.detail, **c.data} for c in checks
            ],
            # The model's proposal and what the guard approved, for review.
            "decision": (
                None
                if run.decision is None
                else {
                    **run.decision.model_dump(mode="json"),
                    "response_brief": _withheld(run.decision.response_brief),
                }
            ),
            "approved_action": None if run.approved is None else run.approved.action,
            "adjustments": [a.model_dump(mode="json") for a in run.adjustments],
            "transition": (
                None
                if transition is None
                else {
                    "from_phase": transition.from_phase.value,
                    "to_phase": transition.to_phase.value,
                    "exit_reason": transition.exit_reason,
                    "source": transition.source,
                }
            ),
            "calls": [call.model_dump(mode="json") for call in run.calls],
        }
    )
    return entry


def build_comparison_result(
    *,
    experiment: ComparisonExperiment,
    adapter: str,
    catalog: ScenarioCatalog,
    cases: Sequence[DecisionCase],
    runs: Sequence[DecisionRun],
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    evaluated = [(run, evaluate_decision(run)) for run in runs]
    dataset = experiment.dataset_path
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
        "schema_version": COMPARISON_SCHEMA_VERSION,
        "kind": "comparison",
        "run_id": f"{started_at:%Y%m%dT%H%M%S%fZ}-{experiment.id}",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "mode": experiment.mode,
        "adapter": adapter,
        "note": FAKE_NOTE if experiment.mode == "fake" else None,
        "experiment": {**experiment.model_dump(mode="json"), "dataset": _display_path(dataset)},
        "aborted": aborted,
        "versions": {
            "app": service.app_version(),
            "litellm": metadata.version("litellm"),
            "python": platform.python_version(),
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "arms": {
                arm.id: {
                    "workflow_version": arm.workflow_version,
                    "prompt": arm.prompt,
                    "component": arm.component,
                    "reasoning_effort": arm.reasoning_effort,
                    "effective_reasoning_effort": _reasoning_effort(experiment, arm),
                }
                for arm in experiment.arms
            },
            "scenarios": scenarios,
            "dataset": {
                "path": _display_path(dataset),
                "sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                "case_count": len(cases),
            },
        },
        "arms": arms,
        "cases": [_case(run, checks) for run, checks in evaluated],
    }


def _reasoning_effort(experiment: ComparisonExperiment, arm: Arm) -> dict[str, str]:
    """Configured wire setting per task, including arms that made no call."""
    tasks: tuple[Task, ...]
    if arm.component is not None:
        tasks = (arm.component,)
    elif arm.workflow_version == "baseline-single-pass@1":
        tasks = ("baseline_response",)
    else:
        tasks = ("decision", "response")
    if experiment.mode == "fake":
        return dict.fromkeys(tasks, "not_applicable")
    if arm.reasoning_effort == "none":
        return dict.fromkeys(tasks, "none")
    if experiment.provider == "baseten":
        # The existing D1 exception owns access to Baseten's D11 table.
        # Fake replay must not import the provider adapter.
        from evals.runners.reasoning import runtime_reasoning_effort

        return {task: runtime_reasoning_effort(task) for task in tasks}
    return dict.fromkeys(tasks, "provider_default")


def _known(value: float | None, *, money: bool = False) -> str:
    if value is None:
        return "unknown"
    return f"${value:.6f}" if money else str(value)


def print_summary(result: dict[str, Any], stdout: Any) -> None:
    for case in result["cases"]:
        if case["skipped"] is not None:
            stdout.write(f"SKIP {case['arm']} {case['id']}: {case['skipped']}\n")
            continue
        mark = "PASS" if case["passed"] else "FAIL"
        failed = [c["name"] for c in case["checks"] if c["status"] == "fail"]
        reason = f" ({', '.join(failed)})" if failed else ""
        stdout.write(f"{mark} {case['arm']} {case['id']}: {case['outcome']}{reason}\n")
    for arm_id, summary in result["arms"].items():
        usage = summary["usage"]
        rates = ", ".join(
            f"{name} {'n/a' if c['rate'] is None else c['rate']}"
            for name, c in summary["checks"].items()
        )
        stdout.write(
            f"[{arm_id}] {summary['passed']}/{summary['cases'] - summary['skipped']} run(s) "
            f"passed, {summary['skipped']} skipped; {usage['llm_calls']} LLM call(s), "
            f"estimated cost {_known(usage['estimated_cost_usd'], money=True)}"
            f"{' (usage incomplete)' if usage['usage_incomplete'] else ''}\n"
            f"  retries: {usage['retry_attempts']} attempt(s) in {usage['retried_calls']} "
            f"call(s); {usage['rate_limited_attempts']} rate-limited attempt(s)\n"
            f"  rates: {rates}\n"
            f"  judge: {summary['judge']['response_behavior_match']}\n"
        )
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")


def failed_runs(result: dict[str, Any]) -> int:
    return sum(summary["failed"] for summary in result["arms"].values())
