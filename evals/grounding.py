"""Runs the canvas grounding experiment and writes its result (M04 D16; REA-94).

A comparison with ``suite: canvas_grounding``: every ``CanvasGroundingCase``
through every ``component: decision`` arm, case by case, each in its own session
(``evals/runners/grounding.py``). Pacing and the retry counters are the M02
comparison's (``evals.comparison.run_paced``, REA-119).

The result file sits in ``evals/results/`` (gitignored) with ``kind:
"canvas_grounding"``. What it says, and what it does not:

* Every check is ``pass``, ``fail`` or ``n/a`` (``evals.evaluators.grounding``).
* A fake-mode file says so in ``note``: keyless runs check the wiring, not
  grounding. Each fake decision is written for its case.
* Each case records the canvas item's tokens as sent and any
  ``canvas_projection_degraded`` event, so D12's 2,000-token target can be
  re-checked. In fake mode the estimator is ``fake``, not a tokenizer.
* The time to the first reply token is not measured: the arm is decision-only.
  ``decision_path_ms`` is the context, the decision call and the guard.
* The judge (``--judge canvas_grounding@3``) is opt-in; without it the judge
  metrics say ``pending``. Unknown usage or cost stays ``null``, never 0.
* A decision text that contains the reference-design canary is withheld.
"""

import asyncio
import hashlib
import platform
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from typing import Any, TextIO

from app.canvas.projection import PROJECTION_VERSION
from app.config import Settings
from app.content.loader import CANARY_PATTERN, ScenarioCatalog
from app.context.budget import ContextMeta
from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.interview import service
from app.persistence.database import build_engine, build_sessionmaker
from app.settings.credentials import CredentialStore
from evals.comparison import effective_reasoning, run_paced
from evals.dataset import CanvasGroundingCase
from evals.evaluators.decision import Check
from evals.evaluators.grounding import arm_summary, canvas_tokens, case_passed, evaluate_grounding
from evals.experiment import Arm, ComparisonExperiment
from evals.results import WITHHELD, _display_path
from evals.runners.grounding import GroundingRun, run_grounding_case

GROUNDING_SCHEMA_VERSION = 1
FAKE_NOTE = (
    "fake replay checks the wiring, not grounding: each fake decision is written for its case."
)


@dataclass
class Progress:
    """The runs finished so far, the case and arm running now, and the judge's state."""

    runs: list[GroundingRun] = field(default_factory=list)
    current: str | None = None
    judgement: dict[str, Any] | None = None
    judge_records: list[dict[str, object]] = field(default_factory=list)


def least_calls(experiment: ComparisonExperiment, cases: Sequence[CanvasGroundingCase]) -> int:
    """One decision call per case and arm, without failures or retries."""
    return len(cases) * len(experiment.arms)


async def run_all(
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: ComparisonExperiment,
    cases: Sequence[CanvasGroundingCase],
    progress: Progress,
    *,
    judge_enabled: bool = False,
) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)

        async def run_one(case: CanvasGroundingCase, arm: Arm) -> GroundingRun:
            return await run_grounding_case(
                sessionmaker,
                settings=settings,
                credentials=credentials,
                catalog=catalog,
                provider=experiment.provider,
                case=case,
                arm=arm,
            )

        await run_paced(
            experiment, cases, progress, run_one=run_one, skip_reason=lambda case, arm: None
        )
        if judge_enabled:
            from evals.evaluators.grounding_judge import (
                create_grounding_judge,
                judge_grounding_targets,
                run_target,
            )

            if experiment.judge is None:
                raise ValueError("missing judge configuration")
            targets = [run_target(run) for run in progress.runs]
            judge = create_grounding_judge(
                settings,
                credentials,
                experiment.judge,
                records=progress.judge_records,
                targets=targets,
            )
            if experiment.mode == "live" and experiment.judge.pace_seconds:
                await asyncio.sleep(experiment.judge.pace_seconds)
            progress.judgement = {}
            await judge_grounding_targets(judge, targets, progress=progress.judgement)
    finally:
        await engine.dispose()


def _withheld(text: str) -> str:
    return WITHHELD if CANARY_PATTERN.search(text) else text


def _canvas(run: GroundingRun) -> dict[str, Any] | None:
    if run.context_meta is None:
        return None
    meta = ContextMeta.model_validate(run.context_meta)
    return {
        "revision_no": run.revision_no,
        "tokens": canvas_tokens(meta),
        "estimator": meta.estimator,
        "degraded": [event.model_dump(mode="json") for event in meta.events],
        "decision_estimated_input_tokens": meta.estimated_input_tokens,
        "input_budget": meta.input_budget,
    }


def _case(run: GroundingRun, checks: Sequence[Check]) -> dict[str, Any]:
    decision = run.decision
    graph = run.case.graph()
    return {
        "id": run.case.id,
        "family": run.case.family,
        "arm": run.arm.id,
        "passed": case_passed(checks),
        "outcome": run.outcome,
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "decision_path_ms": (
            None if run.decision_path_ms is None else round(run.decision_path_ms, 1)
        ),
        "checks": [
            {"name": c.name, "status": c.status, "detail": c.detail, **c.data} for c in checks
        ],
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
        "canvas": _canvas(run),
        "calls": [call.model_dump(mode="json") for call in run.calls],
    }


def _arm_versions(experiment: ComparisonExperiment, arm: Arm) -> dict[str, Any]:
    return {
        "workflow_version": arm.workflow_version,
        "prompt": arm.prompt,
        "component": arm.component,
        "context": arm.context,
        "reasoning_effort": arm.reasoning_effort,
        "effective_reasoning_effort": effective_reasoning(experiment, arm, ("decision",)),
    }


def build_grounding_result(
    *,
    experiment: ComparisonExperiment,
    adapter: str,
    catalog: ScenarioCatalog,
    cases: Sequence[CanvasGroundingCase],
    runs: Sequence[GroundingRun],
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    evaluated = [(run, evaluate_grounding(run)) for run in runs]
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
        "schema_version": GROUNDING_SCHEMA_VERSION,
        "kind": "canvas_grounding",
        "run_id": f"{started_at:%Y%m%dT%H%M%S%fZ}-{experiment.id}",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "mode": experiment.mode,
        "adapter": adapter,
        "note": FAKE_NOTE if experiment.mode == "fake" else None,
        "experiment": {
            **experiment.model_dump(
                mode="json", exclude={"judge"} if experiment.judge is None else set()
            ),
            "dataset": _display_path(dataset),
        },
        "aborted": aborted,
        "versions": {
            "app": service.app_version(),
            "litellm": metadata.version("litellm"),
            "python": platform.python_version(),
            "projection_version": PROJECTION_VERSION,
            "max_output_tokens": {"decision": TASK_MAX_OUTPUT_TOKENS["decision"]},
            "arms": {arm.id: _arm_versions(experiment, arm) for arm in experiment.arms},
            "scenarios": scenarios,
            "dataset": {
                "path": _display_path(dataset),
                "sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                "case_count": len(cases),
            },
        },
        "arms": {
            arm.id: arm_summary(arm, [(r, c) for r, c in evaluated if r.arm.id == arm.id])
            for arm in experiment.arms
        },
        "cases": [_case(run, checks) for run, checks in evaluated],
    }


def _known(value: float | None, *, money: bool = False) -> str:
    if value is None:
        return "unknown"
    return f"${value:.6f}" if money else str(value)


def print_summary(result: dict[str, Any], stdout: TextIO) -> None:
    for case in result["cases"]:
        mark = "PASS" if case["passed"] else "FAIL"
        failed = [c["name"] for c in case["checks"] if c["status"] == "fail"]
        reason = f" ({', '.join(failed)})" if failed else ""
        stdout.write(
            f"{mark} {case['arm']} {case['family']} {case['id']}: {case['outcome']}{reason}\n"
        )
    judgement = result.get("judge") or {}
    for arm_id, summary in result["arms"].items():
        usage = summary["usage"]
        canvas = summary["canvas"]
        judged = judgement.get("arms", {}).get(arm_id)
        decision = usage["by_task"].get("decision")
        tokens = (
            "decision: no call"
            if decision is None
            else f"decision: {decision['calls']} call(s), "
            f"input {_known(decision['input_tokens'])}, "
            f"output {_known(decision['output_tokens'])}"
        )
        checks = ", ".join(
            f"{name} {c['pass']}/{c['pass'] + c['fail']}" for name, c in summary["checks"].items()
        )
        stdout.write(
            f"[{arm_id}] {summary['passed']}/{summary['cases']} run(s) passed\n"
            f"  checks: {checks}\n"
            f"  canvas tokens ({', '.join(canvas['estimators']) or 'no estimate'}): "
            f"{canvas['tokens']}; degraded in {canvas['degraded_runs']} run(s)\n"
            f"  {tokens}\n"
            f"  {usage['llm_calls']} attempt(s), estimated cost "
            f"{_known(usage['estimated_cost_usd'], money=True)}"
            f"{' (usage incomplete)' if usage['usage_incomplete'] else ''}; retries: "
            f"{usage['retry_attempts']} attempt(s) in {usage['retried_calls']} call(s); "
            f"{usage['rate_limited_attempts']} rate-limited attempt(s)\n"
            f"  decision path ms: {summary['decision_path_ms'] or 'unknown'}\n"
            f"  judge: {summary['judge'] if judged is None else judged['design_relevance']}\n"
        )
    if judgement:
        stdout.write(
            f"[judge] {judgement.get('judge')}: status {judgement.get('status')}, "
            f"{len(judgement.get('failures', []))} failed call(s), "
            f"{len(judgement.get('human_review', []))} verdict(s) for human review\n"
        )
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")


def failed_runs(result: dict[str, Any]) -> int:
    return sum(summary["failed"] for summary in result["arms"].values())
