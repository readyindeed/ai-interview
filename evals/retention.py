"""Runs the context retention experiment and writes its result (M03 D15, A11, A18; REA-57).

A comparison with ``suite: context_retention``: every ``ContextRetentionCase``
through every ``component: decision`` arm (``full_history`` and
``phase_summaries``), case by case, each in its own session
(``evals/runners/retention.py``). The pacing and the retry counters are the
M02 comparison's (``evals.comparison.run_paced``, REA-119).

The result file sits in ``evals/results/`` (gitignored) with ``kind:
"context_retention"``. What it says, and what it does not:

* Every check is ``pass``, ``fail`` or ``n/a`` (``evals.evaluators.retention``).
* A fake-mode file says so in ``note``: keyless runs check the wiring, not
  retention. The fake summaries keep every seeded fact by construction, and the
  full history keeps them trivially.
* Summary calls are reported apart from decision calls (``usage.by_task``),
  with their own reasoning setting (A11).
* The whole-turn time to the first reply token is not measured: both arms are
  decision-only (A18). ``decision_path_ms`` is the summary calls, the decision
  call and the guard.
* The judge (``--judge context_retention@1``) is opt-in; without it the judge
  metrics say ``pending``. Unknown usage or cost stays ``null``, never 0.
* A decision or summary text that contains the reference-design canary is withheld.
"""

import asyncio
import hashlib
import platform
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from typing import Any, TextIO

from app.config import Settings
from app.content.loader import CANARY_PATTERN, ScenarioCatalog
from app.content.prompts import default_registry
from app.context.budget import ContextMeta
from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.interview import service
from app.llm.contracts import Task
from app.persistence.database import build_engine, build_sessionmaker
from app.settings.credentials import CredentialStore
from evals.comparison import effective_reasoning, run_paced
from evals.dataset import ContextRetentionCase
from evals.evaluators.decision import Check
from evals.evaluators.retention import arm_summary, case_passed, evaluate_retention
from evals.experiment import Arm, ComparisonExperiment
from evals.results import WITHHELD, _display_path
from evals.runners.retention import RetentionRun, run_retention_case

RETENTION_SCHEMA_VERSION = 1
FAKE_NOTE = (
    "fake replay checks the wiring, not retention: the fake summaries keep every seeded "
    "fact by construction, and the full history keeps them trivially."
)


@dataclass
class Progress:
    """The runs finished so far, the case and arm running now, and the judge's state."""

    runs: list[RetentionRun] = field(default_factory=list)
    current: str | None = None
    judgement: dict[str, Any] | None = None
    judge_records: list[dict[str, object]] = field(default_factory=list)


def summary_calls(case: ContextRetentionCase, arm: Arm) -> int:
    """The summary calls one run makes when nothing fails: one per completed phase."""
    return len(case.phases) if arm.context == "phase_summaries" else 0


def least_calls(experiment: ComparisonExperiment, cases: Sequence[ContextRetentionCase]) -> int:
    """Every run's decision call and summary calls, without failures or retries."""
    return sum(1 + summary_calls(case, arm) for case in cases for arm in experiment.arms)


async def run_all(
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: ComparisonExperiment,
    cases: Sequence[ContextRetentionCase],
    progress: Progress,
    *,
    judge_enabled: bool = False,
) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)

        async def run_one(case: ContextRetentionCase, arm: Arm) -> RetentionRun:
            return await run_retention_case(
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
            from evals.evaluators.retention_judge import (
                create_retention_judge,
                judge_retention_runs,
            )

            if experiment.judge is None:
                raise ValueError("missing judge configuration")
            judge = create_retention_judge(
                settings,
                credentials,
                experiment.judge,
                records=progress.judge_records,
                runs=progress.runs,
            )
            if experiment.mode == "live" and experiment.judge.pace_seconds:
                await asyncio.sleep(experiment.judge.pace_seconds)
            progress.judgement = {}
            await judge_retention_runs(judge, progress.runs, progress=progress.judgement)
    finally:
        await engine.dispose()


def _withheld(text: str) -> str:
    return WITHHELD if CANARY_PATTERN.search(text) else text


def _meta(run: RetentionRun) -> dict[str, Any] | None:
    if run.context_meta is None:
        return None
    meta = ContextMeta.model_validate(run.context_meta)
    return {
        "policy_version": meta.policy_version,
        "estimated_input_tokens": meta.estimated_input_tokens,
        "input_budget": meta.input_budget,
        "estimator": meta.estimator,
        "tokenizer_fallback": meta.tokenizer_fallback,
        "compressed_items": sum(1 for item in meta.items if item.action != "kept"),
    }


def _case(run: RetentionRun, checks: Sequence[Check]) -> dict[str, Any]:
    decision = run.decision
    return {
        "id": run.case.id,
        "arm": run.arm.id,
        "context": run.arm.context,
        "passed": case_passed(checks),
        "outcome": run.outcome,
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
        "decision_context": _meta(run),
        "summaries": [
            {
                "phase": s.phase,
                "llm_call_id": s.llm_call_id,
                "summary_text": _withheld(str(s.content.get("summary_text", ""))),
                "facts": [
                    {**f, "statement": _withheld(str(f.get("statement", "")))}
                    for f in s.content.get("facts", [])
                ],
            }
            for s in run.summaries
        ],
        "calls": [call.model_dump(mode="json") for call in run.calls],
    }


def _arm_versions(experiment: ComparisonExperiment, arm: Arm) -> dict[str, Any]:
    tasks: tuple[Task, ...] = (
        ("decision", "summary") if arm.context == "phase_summaries" else ("decision",)
    )
    return {
        "workflow_version": arm.workflow_version,
        "prompt": arm.prompt,
        "component": arm.component,
        "context": arm.context,
        "reasoning_effort": arm.reasoning_effort,
        # A11: the setting of every task the arm calls, summaries included.
        "effective_reasoning_effort": effective_reasoning(experiment, arm, tasks),
    }


def build_retention_result(
    *,
    experiment: ComparisonExperiment,
    adapter: str,
    catalog: ScenarioCatalog,
    cases: Sequence[ContextRetentionCase],
    runs: Sequence[RetentionRun],
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    evaluated = [(run, evaluate_retention(run)) for run in runs]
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
        "schema_version": RETENTION_SCHEMA_VERSION,
        "kind": "context_retention",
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
            "max_output_tokens": {
                "decision": TASK_MAX_OUTPUT_TOKENS["decision"],
                "summary": TASK_MAX_OUTPUT_TOKENS["summary"],
            },
            "summary_prompt": default_registry().version_label("summary"),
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


def _tokens(usage: dict[str, Any], task: str) -> str:
    entry = usage["by_task"].get(task)
    if entry is None:
        return f"{task}: no call"
    return (
        f"{task}: {entry['calls']} call(s), input {_known(entry['input_tokens'])} "
        f"(cached {_known(entry['cached_input_tokens'])}), output {_known(entry['output_tokens'])}"
    )


def print_summary(result: dict[str, Any], stdout: TextIO) -> None:
    for case in result["cases"]:
        mark = "PASS" if case["passed"] else "FAIL"
        failed = [c["name"] for c in case["checks"] if c["status"] == "fail"]
        reason = f" ({', '.join(failed)})" if failed else ""
        stdout.write(f"{mark} {case['arm']} {case['id']}: {case['outcome']}{reason}\n")
    judgement = result.get("judge") or {}
    for arm_id, summary in result["arms"].items():
        usage = summary["usage"]
        facts = summary["fact_retention"]
        latency = summary["decision_path_ms"]
        judged = judgement.get("arms", {}).get(arm_id)
        stdout.write(
            f"[{arm_id}] context {summary['context']}: {summary['passed']}/{summary['cases']} "
            f"run(s) passed; facts in pack {facts['retained']}/{facts['facts']} "
            f"(rate {_known(facts['rate'])})\n"
            f"  {_tokens(usage, 'decision')}\n"
            f"  {_tokens(usage, 'summary')}\n"
            f"  {usage['llm_calls']} attempt(s), estimated cost "
            f"{_known(usage['estimated_cost_usd'], money=True)}"
            f"{' (usage incomplete)' if usage['usage_incomplete'] else ''}; retries: "
            f"{usage['retry_attempts']} attempt(s) in {usage['retried_calls']} call(s); "
            f"{usage['rate_limited_attempts']} rate-limited attempt(s)\n"
            f"  decision path ms: {'unknown' if latency is None else latency}\n"
            f"  judge: {summary['judge'] if judged is None else judged}\n"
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
