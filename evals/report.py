"""Runs a report experiment and writes its result (M06 D16, A15; REA-79).

A comparison with ``suite: report_criterion`` or ``suite: report``: every case
of its dataset through every arm, case by case, each in its own seeded session
(``evals/runners/report.py``). Pacing and the retry counters are the M02
comparison's (``evals.comparison.run_paced``, REA-119).

The result file sits in ``evals/results/`` (gitignored) with ``kind:
"report"``. What it says, and what it does not:

* ``split`` is ``dev`` or ``heldout``: one file holds one split, so held-out
  results are never mixed with dev ones.
* Every check is ``pass``, ``fail`` or ``n/a`` (``evals.evaluators.report``).
* ``labels``: agreement with the human labels of the dataset
  (``evals/labels/report/<suite>-<split>.jsonl``), per labeller and criterion,
  or ``pending`` when there are none. Fake results are scripted, so agreement
  in fake mode says nothing about a model.
* ``arms_agreement``: how often the arms give the same status and score to the
  same case and criterion (the first arm against each other one).
* ``judge``: evidence support per arm when ``--judge`` ran; ``uncertain`` goes
  to human review and stays out of the rate.
* Unknown usage stays ``null``, never 0; ``usage_incomplete`` says when it is
  partial.
"""

import asyncio
import hashlib
import platform
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Any, TextIO

from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.context.limits import TASK_INPUT_CAPS, TASK_MAX_OUTPUT_TOKENS
from app.interview import service
from app.persistence.database import build_engine, build_sessionmaker
from app.reports.prompts import REPORT_TASKS
from app.reports.service import WORKFLOW_VERSION
from app.settings.credentials import CredentialStore
from evals.comparison import run_paced
from evals.dataset import ReportCriterionCase
from evals.evaluators.decision import Check
from evals.evaluators.report import arm_summary, case_passed, evaluate_report, report_items
from evals.experiment import REPO_ROOT, Arm, ComparisonExperiment
from evals.report_labels import agreement, label_agreement, labeller_agreement, load_labels
from evals.results import _display_path
from evals.runners.report import AnyReportCase, ReportRun, run_report_case, skip_reason

REPORT_SCHEMA_VERSION = 1
LABELS_DIR = REPO_ROOT / "evals" / "labels" / "report"
FAKE_NOTE = (
    "fake replay checks the wiring, the validation and the evaluators, not the model: "
    "each case scripts its own answers."
)


@dataclass
class Progress:
    runs: list[ReportRun] = field(default_factory=list)
    current: str | None = None
    judgement: dict[str, Any] | None = None
    judge_records: list[dict[str, object]] = field(default_factory=list)


def split_of(path: Path) -> str:
    return "heldout" if "heldout" in path.parts else "dev"


def labels_path(experiment: ComparisonExperiment) -> Path:
    return LABELS_DIR / f"{experiment.suite}-{split_of(experiment.dataset_path)}.jsonl"


def calls_per_run(case: AnyReportCase, arm: Arm, criteria: int) -> int:
    """Calls of one run when nothing fails or is retried."""
    if isinstance(case, ReportCriterionCase):
        return 1
    return 2 if arm.strategy == "single_pass" else criteria + 1


def least_calls(
    experiment: ComparisonExperiment, cases: Sequence[AnyReportCase], catalog: ScenarioCatalog
) -> int:
    total = 0
    for case in cases:
        scenario = catalog.get(case.scenario_id)
        criteria = len(scenario.rubric.criteria) if scenario is not None else 0
        total += sum(calls_per_run(case, arm, criteria) for arm in experiment.arms)
    return total


async def run_all(
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: ComparisonExperiment,
    cases: Sequence[AnyReportCase],
    progress: Progress,
    *,
    judge_enabled: bool = False,
) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)

        async def run_one(case: AnyReportCase, arm: Arm) -> ReportRun:
            return await run_report_case(
                sessionmaker,
                settings=settings,
                credentials=credentials,
                catalog=catalog,
                provider=experiment.provider,
                case=case,
                arm=arm,
                call_pace_seconds=experiment.call_pace_seconds,
            )

        await run_paced(
            experiment,
            cases,
            progress,
            run_one=run_one,
            skip_reason=lambda case, arm: skip_reason(case, arm, settings),
        )
        if judge_enabled:
            from evals.evaluators.report_judge import (
                create_report_judge,
                judge_items,
                judge_report_runs,
            )

            if experiment.judge is None:
                raise ValueError("missing judge configuration")
            judge = create_report_judge(
                settings,
                credentials,
                experiment.judge,
                records=progress.judge_records,
                items=judge_items(progress.runs),
            )
            if experiment.mode == "live" and experiment.judge.pace_seconds:
                await asyncio.sleep(experiment.judge.pace_seconds)
            progress.judgement = {}
            await judge_report_runs(judge, progress.runs, progress=progress.judgement)
    finally:
        await engine.dispose()


def _case(run: ReportRun, checks: Sequence[Check]) -> dict[str, Any]:
    case = run.case
    return {
        "id": case.id,
        "family": case.family if isinstance(case, ReportCriterionCase) else None,
        "completion_kind": case.completion_kind,
        "arm": run.arm.id,
        "skipped": run.skipped,
        "passed": case_passed(checks) if run.skipped is None else None,
        "outcome": run.outcome,
        "error_code": run.error_code,
        "job_ms": None if run.job_ms is None else round(run.job_ms, 1),
        "checks": [
            {"name": c.name, "status": c.status, "detail": c.detail, **c.data} for c in checks
        ],
        # Model output about synthetic cases only (never real sessions).
        "results": [r.model_dump(mode="json") for r in run.results],
        "scores": None if run.scores is None else run.scores.model_dump(mode="json"),
        "synthesis": None if run.synthesis is None else run.synthesis.model_dump(mode="json"),
        "calls": [call.model_dump(mode="json") for call in run.calls],
    }


def _labels(experiment: ComparisonExperiment, runs: Sequence[ReportRun]) -> dict[str, Any]:
    path = labels_path(experiment)
    labels = load_labels(path)
    by_arm = {}
    for arm in experiment.arms:
        own = [run for run in runs if run.arm.id == arm.id and run.skipped is None]
        by_arm[arm.id] = {
            "status": "measured" if labels else "pending",
            "file": _display_path(path),
            "by_labeller": label_agreement(report_items(own), labels) if labels else {},
        }
    return {"arms": by_arm, "labellers": labeller_agreement(labels)}


def _arms_agreement(experiment: ComparisonExperiment, runs: Sequence[ReportRun]) -> dict[str, Any]:
    if len(experiment.arms) < 2:
        return {}
    first, *others = experiment.arms
    base = {item.key: item for item in report_items([r for r in runs if r.arm.id == first.id])}
    return {
        f"{first.id} vs {arm.id}": agreement(
            report_items([r for r in runs if r.arm.id == arm.id]), base
        )
        for arm in others
    }


def build_report_result(
    *,
    experiment: ComparisonExperiment,
    adapter: str,
    catalog: ScenarioCatalog,
    cases: Sequence[AnyReportCase],
    runs: Sequence[ReportRun],
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    evaluated = [(run, evaluate_report(run)) for run in runs]
    scenarios = {}
    for scenario_id in sorted({case.scenario_id for case in cases}):
        scenario = catalog.get(scenario_id)
        if scenario is not None:
            scenarios[scenario_id] = {
                "version": scenario.meta.version,
                "content_hash": scenario.content_hash,
                "rubric_version": scenario.rubric.rubric_version,
            }
    arms = {
        arm.id: arm_summary(arm, [(r, c) for r, c in evaluated if r.arm.id == arm.id])
        for arm in experiment.arms
    }
    labels = _labels(experiment, runs)
    for arm_id, found in labels["arms"].items():
        arms[arm_id]["labels"] = found
    path = experiment.dataset_path
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "kind": "report",
        "suite": experiment.suite,
        "split": split_of(path),
        "run_id": f"{started_at:%Y%m%dT%H%M%S%fZ}-{experiment.id}",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "mode": experiment.mode,
        "adapter": adapter,
        "note": FAKE_NOTE if experiment.mode == "fake" else None,
        "experiment": experiment.model_dump(mode="json", exclude={"judge"}),
        "aborted": aborted,
        "versions": {
            "app": service.app_version(),
            "litellm": metadata.version("litellm"),
            "python": platform.python_version(),
            "workflow_version": WORKFLOW_VERSION,
            "max_output_tokens": {t: TASK_MAX_OUTPUT_TOKENS[t] for t in REPORT_TASKS},
            "input_caps": {t: TASK_INPUT_CAPS[t] for t in REPORT_TASKS},
            "arms": {
                arm.id: {
                    "workflow_version": arm.workflow_version,
                    "prompt": arm.prompt,
                    "strategy": arm.strategy,
                    "rubric_anchors": arm.rubric_anchors,
                }
                for arm in experiment.arms
            },
            "scenarios": scenarios,
            "dataset": {
                "path": _display_path(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "case_count": len(cases),
            },
        },
        "arms": arms,
        "labellers": labels["labellers"],
        "arms_agreement": _arms_agreement(experiment, runs),
        "cases": [_case(run, checks) for run, checks in evaluated],
    }


def _known(value: float | int | None, *, money: bool = False) -> str:
    if value is None:
        return "unknown"
    return f"${value:.6f}" if money else str(value)


def _rate(value: float | None) -> str:
    return "n/a" if value is None else str(value)


def print_summary(result: dict[str, Any], stdout: TextIO) -> None:
    stdout.write(f"suite {result['suite']}, split {result['split']}\n")
    for case in result["cases"]:
        if case["skipped"] is not None:
            stdout.write(f"SKIP {case['arm']} {case['id']}: {case['skipped']}\n")
            continue
        mark = "PASS" if case["passed"] else "FAIL"
        failed = [c["name"] for c in case["checks"] if c["status"] == "fail"]
        reason = f" ({', '.join(failed)})" if failed else ""
        code = f" {case['error_code']}" if case["error_code"] else ""
        stdout.write(f"{mark} {case['arm']} {case['id']}: {case['outcome']}{code}{reason}\n")
    for arm_id, summary in result["arms"].items():
        usage = summary["usage"]
        checks = ", ".join(
            f"{name} {c['pass']}/{c['pass'] + c['fail']}" for name, c in summary["checks"].items()
        )
        tasks = "; ".join(
            f"{task}: {t['attempts']} attempt(s), truncated {t['decision_truncated']['attempts']}, "
            f"timeouts {t['provider_timeout']['attempts']}, largest output "
            f"{_known(t['output_tokens_max'])} of {t['output_limit']}, largest input "
            f"{_known(t['input_tokens_max'])} of {t['input_limit']}, call ms "
            f"{t['latency_ms'] or 'unknown'}"
            for task, t in summary["by_task"].items()
        )
        labels = summary["labels"]
        stdout.write(
            f"[{arm_id}] {summary['strategy']}, anchors {summary['rubric_anchors']}: "
            f"{summary['passed']}/{summary['cases']} run(s) passed\n"
            f"  checks: {checks}\n"
            f"  invalid output {_rate(summary['invalid_output']['rate'])}; "
            f"error codes {summary['error_codes'] or 'none'}\n"
            f"  statuses {summary['statuses']}\n"
            f"  {tasks or 'no calls'}\n"
            f"  job ms: {summary['job_ms'] or 'unknown'}\n"
            f"  {usage['llm_calls']} attempt(s), input {_known(usage['input_tokens'])}, "
            f"output {_known(usage['output_tokens'])}, estimated cost "
            f"{_known(usage['estimated_cost_usd'], money=True)}"
            f"{' (usage incomplete)' if usage['usage_incomplete'] else ''}\n"
            f"  labels: {labels['status']} ({labels['file']})\n"
        )
        for labeller, found in labels["by_labeller"].items():
            overall = found["all"]
            stdout.write(
                f"    {labeller}: status {_rate(overall['status_rate'])}, score exact "
                f"{_rate(overall['score_exact_rate'])}, within 1 "
                f"{_rate(overall['score_within_1_rate'])} over {overall['items']} item(s)\n"
            )
    for pair, found in result["arms_agreement"].items():
        overall = found["all"]
        stdout.write(
            f"[{pair}] same status {_rate(overall['status_rate'])}, same score "
            f"{_rate(overall['score_exact_rate'])} over {overall['items']} item(s)\n"
        )
    judge = result.get("judge")
    if judge and judge.get("arms"):
        for arm_id, counts in judge["arms"].items():
            stdout.write(
                f"[judge {arm_id}] support {_rate(counts['support_rate'])}: pass {counts['pass']}, "
                f"fail {counts['fail']}, uncertain {counts['uncertain']}, "
                f"failed {counts['failed']}\n"
            )
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")


def failed_runs(result: dict[str, Any]) -> int:
    return sum(summary["failed"] for summary in result["arms"].values())
