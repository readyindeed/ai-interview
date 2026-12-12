"""The result file of one run: configuration, versions, per-case outcome, usage, cost.

One JSON file per run in ``evals/results/`` (gitignored, never in the image).
Unknown values stay ``null`` (D13): a total cost is given only when every call's
cost is known; ``estimated_cost_usd_known`` sums the known part.

An output that contains the reference-design canary is withheld, so the marker
never lands in a result file.
"""

import hashlib
import json
import platform
import statistics
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from importlib import metadata
from pathlib import Path, PurePath
from typing import Any

from app.content.loader import CANARY_PATTERN, ScenarioCatalog
from app.interview import baseline, service
from evals.evaluators.decision import _retries
from evals.evaluators.deterministic import EvaluatorResult
from evals.experiment import BASELINE_PROMPT, REPO_ROOT, Experiment
from evals.runners.baseline import CallRecord, CaseRun

RESULTS_DIR = REPO_ROOT / "evals" / "results"
RESULT_SCHEMA_VERSION = 1
WITHHELD = "[withheld: contains a reference-design canary]"


def _posix_relative(path: PurePath, root: PurePath) -> str:
    """``path`` relative to ``root`` when it is inside it, always written with ``/``.

    ``as_posix()`` instead of ``str()``: ``str()`` uses the path flavour's separator,
    so a run on Windows would otherwise store ``evals\\datasets\\...`` (REA-115).
    Pure paths only (no filesystem access), so a test can pass a
    ``PureWindowsPath`` and check the Windows case on any OS.
    """
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _display_path(path: Path) -> str:
    return _posix_relative(path.resolve(), REPO_ROOT)


def _sum(values: Sequence[int | None]) -> int | None:
    """The sum of the known values; ``None`` when no value is known (never 0)."""
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _spread(values: Sequence[float | None]) -> dict[str, float] | None:
    known = [v for v in values if v is not None]
    if not known:
        return None
    return {
        "min": round(min(known), 1),
        "median": round(statistics.median(known), 1),
        "max": round(max(known), 1),
    }


def _summary(runs: Sequence[CaseRun], passed: int) -> dict[str, Any]:
    calls: list[CallRecord] = [call for run in runs for call in run.calls]
    costs = [call.estimated_cost_usd for call in calls]
    known_costs = [c for c in costs if c is not None]
    known_cost = float(sum(known_costs, Decimal(0))) if known_costs else None
    usage_unknown = any(call.input_tokens is None or call.output_tokens is None for call in calls)
    return {
        "cases": len(runs),
        "passed": passed,
        "failed": len(runs) - passed,
        # Attempts, retries included; the retry counters as in every comparison
        # suite (REA-119): known counts, so 0 is a real 0.
        "llm_calls": len(calls),
        **_retries(calls),
        "input_tokens": _sum([c.input_tokens for c in calls]),
        "output_tokens": _sum([c.output_tokens for c in calls]),
        "reasoning_tokens": _sum([c.reasoning_tokens for c in calls]),
        "estimated_cost_usd": known_cost if calls and None not in costs else None,
        "estimated_cost_usd_known": known_cost,
        "usage_incomplete": usage_unknown or None in costs,
        "ttft_ms": _spread([c.ttft_ms for c in calls]),
        "latency_ms": _spread([c.latency_ms for c in calls]),
    }


def _case(run: CaseRun, results: Sequence[EvaluatorResult]) -> dict[str, Any]:
    output = run.output
    return {
        "id": run.case.id,
        "category": run.case.category,
        "passed": all(r.passed for r in results),
        "outcome": run.outcome,
        "output": WITHHELD if CANARY_PATTERN.search(output) else output,
        "prompt_messages": len(run.prompt),
        "evaluators": [{"name": r.name, "passed": r.passed, "detail": r.detail} for r in results],
        "calls": [call.model_dump(mode="json") for call in run.calls],
    }


def build_result(
    *,
    experiment: Experiment,
    adapter: str,
    catalog: ScenarioCatalog,
    evaluated: Sequence[tuple[CaseRun, Sequence[EvaluatorResult]]],
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    dataset = experiment.dataset_path
    scenarios = {}
    for scenario_id in sorted({run.case.scenario_id for run, _ in evaluated}):
        scenario = catalog.get(scenario_id)
        if scenario is not None:
            scenarios[scenario_id] = {
                "version": scenario.meta.version,
                "content_hash": scenario.content_hash,
            }
    passed = sum(1 for _, results in evaluated if all(r.passed for r in results))
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "run_id": f"{started_at:%Y%m%dT%H%M%S%fZ}-{experiment.id}",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "mode": experiment.mode,
        "adapter": adapter,
        "experiment": {**experiment.model_dump(mode="json"), "dataset": _display_path(dataset)},
        # Set when a case crashed: the cases below are the ones that finished.
        "aborted": aborted,
        "versions": {
            "app": service.app_version(),
            "litellm": metadata.version("litellm"),
            "python": platform.python_version(),
            "workflow_version": baseline.WORKFLOW_VERSION,
            "prompt": BASELINE_PROMPT,
            "max_output_tokens": baseline.MAX_OUTPUT_TOKENS,
            "scenarios": scenarios,
            "dataset": {
                "path": _display_path(dataset),
                "sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                "case_count": len(evaluated),
            },
        },
        "summary": _summary([run for run, _ in evaluated], passed),
        "cases": [_case(run, results) for run, results in evaluated],
    }


def write_result(results_dir: Path, result: dict[str, Any]) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"{result['run_id']}.json"
    # "x": a result file is never overwritten.
    with path.open("x", encoding="utf-8") as file:
        file.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    return path
