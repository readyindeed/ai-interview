"""Re-judges the stored decisions of a canvas grounding run (REA-136).

``python -m evals rejudge <experiment.yaml> <result.json> --judge canvas_grounding@3``
rates the decisions an earlier ``suite: canvas_grounding`` run recorded, with
the current judge, and makes no interviewer call. Human labels belong to the
outputs of one run; a new run would make new decisions, which the labels do not
describe. Re-judging the same outputs is what lets a new judge version be
compared with the labels, and with the old version, fairly.

**What it rebuilds.** The judge input of a fresh run (``grounding_judge_input``)
holds the case's transcript and reference focus, the decision, and the canvas
element exactly as the decision call received it. A result file keeps the
decision and the frozen revision number but not the messages, so the canvas is
projected again from the case's graph. The projection is deterministic (D11),
so this gives the same bytes when:

* the dataset is the one the run used (its SHA-256 is in the result),
* the projection version is the one the run used, and
* the run's canvas was not degraded (a degraded projection depends on the
  context budget of that call, which the result does not keep).

The first two refuse the whole file; a degraded canvas, a missing decision or a
decision withheld for a reference-design canary skips that run, with its reason.

**What it writes.** Its own result file, ``kind: "canvas_grounding_rejudge"``,
which names the source run and the SHA-256 of the source file. The source file
is only read. Unknown usage or cost stays ``null``, never 0.
"""

import hashlib
import json
import platform
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Any, TextIO

from pydantic import ValidationError

from app.canvas.projection import PROJECTION_VERSION, render_canvas_context
from app.config import Settings
from app.interview import service
from app.interview.domain.decision import InterviewDecision
from app.settings.credentials import CredentialStore
from evals.comparison import judge_usage
from evals.dataset import CanvasGroundingCase
from evals.evaluators.grounding_judge import (
    GroundingTarget,
    create_grounding_judge,
    judge_grounding_targets,
    judge_input_for,
)
from evals.experiment import ComparisonExperiment
from evals.grounding import GROUNDING_SCHEMA_VERSION
from evals.results import WITHHELD, _display_path

REJUDGE_SCHEMA_VERSION = 1
FAKE_NOTE = "fake judge on stored decisions: checks the wiring only, not a quality measure."


class RejudgeError(Exception):
    """The stored run cannot be re-judged with this experiment. The message says why."""


@dataclass(frozen=True)
class Source:
    """A stored grounding run, ready to be judged again."""

    path: Path
    sha256: str
    run_id: str
    targets: tuple[GroundingTarget, ...]

    @property
    def judged(self) -> int:
        return sum(1 for target in self.targets if target.item is not None)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_source(
    path: Path, experiment: ComparisonExperiment, cases: Sequence[CanvasGroundingCase]
) -> Source:
    """The targets of the run stored at ``path``. Raises ``RejudgeError`` when the file
    is not a grounding result of ``experiment`` on the current dataset and projection."""
    raw = path.read_bytes()
    try:
        result = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise RejudgeError(f"{path.name} is not a JSON result file") from None
    if not isinstance(result, dict) or result.get("kind") != "canvas_grounding":
        raise RejudgeError(f"{path.name} is not a canvas_grounding result")
    if result.get("schema_version") != GROUNDING_SCHEMA_VERSION:
        raise RejudgeError(f"unsupported result schema version {result.get('schema_version')!r}")
    try:
        targets = _targets(result, experiment, cases)
    except KeyError, TypeError, AttributeError:
        # A field is missing or has the wrong type: a refusal, not a traceback.
        raise RejudgeError(f"{path.name} is an incomplete canvas_grounding result") from None
    return Source(
        path=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        run_id=result["run_id"],
        targets=targets,
    )


def _targets(
    result: dict[str, Any],
    experiment: ComparisonExperiment,
    cases: Sequence[CanvasGroundingCase],
) -> tuple[GroundingTarget, ...]:
    if not isinstance(result["run_id"], str):
        raise TypeError("run_id")
    if result["experiment"]["id"] != experiment.id:
        raise RejudgeError(
            f"the result is from experiment {result['experiment']['id']!r}, not {experiment.id!r}"
        )
    if result["mode"] != experiment.mode:
        raise RejudgeError(
            f"the result's mode is {result['mode']}; the experiment's mode is {experiment.mode}"
        )
    versions = result["versions"]
    if versions["dataset"]["sha256"] != _sha256(experiment.dataset_path):
        raise RejudgeError("the dataset changed since the run: its SHA-256 differs")
    if versions["projection_version"] != PROJECTION_VERSION:
        raise RejudgeError(
            f"the run used projection version {versions['projection_version']}, "
            f"this code writes {PROJECTION_VERSION}"
        )
    by_id = {case.id: case for case in cases}
    arms = {arm.id for arm in experiment.arms}
    targets = []
    for stored in result["cases"]:
        case = by_id.get(stored["id"])
        if case is None:
            raise RejudgeError(f"unknown case id in the result: {stored['id']}")
        if stored["arm"] not in arms:
            raise RejudgeError(f"unknown arm in the result: {stored['arm']}")
        targets.append(_target(case, stored))
    return tuple(targets)


def _target(case: CanvasGroundingCase, stored: dict[str, Any]) -> GroundingTarget:
    arm = stored["arm"]
    decision, canvas = stored["decision"], stored["canvas"]
    if decision is None:
        return GroundingTarget(case, arm, None, "no decision")
    if WITHHELD in (decision["assessment_note"], decision["response_brief"]):
        return GroundingTarget(case, arm, None, "decision withheld")
    if canvas is None or canvas["revision_no"] is None:
        return GroundingTarget(case, arm, None, "no canvas")
    if canvas["degraded"]:
        return GroundingTarget(case, arm, None, "canvas degraded")
    try:
        parsed = InterviewDecision.model_validate(decision)
    except ValidationError:
        raise RejudgeError(f"case {case.id!r}: the stored decision is not valid") from None
    element = render_canvas_context(case.graph(), canvas["revision_no"], "full").content
    return GroundingTarget(case, arm, judge_input_for(case, arm, element, parsed))


@dataclass
class Progress:
    """The judge's state, kept even when the run stops early."""

    judgement: dict[str, Any] | None = None
    judge_records: list[dict[str, object]] = field(default_factory=list)


async def run_rejudge(
    settings: Settings,
    credentials: CredentialStore,
    experiment: ComparisonExperiment,
    source: Source,
    progress: Progress,
) -> None:
    if experiment.judge is None:
        raise ValueError("missing judge configuration")
    judge = create_grounding_judge(
        settings,
        credentials,
        experiment.judge,
        records=progress.judge_records,
        targets=source.targets,
    )
    progress.judgement = {}
    await judge_grounding_targets(judge, source.targets, progress=progress.judgement)


def build_rejudge_result(
    *,
    experiment: ComparisonExperiment,
    adapter: str,
    source: Source,
    progress: Progress,
    started_at: datetime,
    finished_at: datetime,
    aborted: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    if experiment.judge is None:
        raise ValueError("missing judge configuration")
    dataset = experiment.dataset_path
    return {
        "schema_version": REJUDGE_SCHEMA_VERSION,
        "kind": "canvas_grounding_rejudge",
        "run_id": f"{started_at:%Y%m%dT%H%M%S%fZ}-{experiment.id}-rejudge",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "mode": experiment.mode,
        "adapter": adapter,
        "note": FAKE_NOTE if experiment.mode == "fake" else None,
        "source": {
            "run_id": source.run_id,
            "path": _display_path(source.path),
            "sha256": source.sha256,
        },
        "experiment": {"id": experiment.id, "judge": experiment.judge.model_dump(mode="json")},
        "aborted": aborted,
        "versions": {
            "app": service.app_version(),
            "litellm": metadata.version("litellm"),
            "python": platform.python_version(),
            "projection_version": PROJECTION_VERSION,
            "dataset": {
                "path": _display_path(dataset),
                "sha256": _sha256(dataset),
            },
        },
        "skipped": [
            {"case": t.case.id, "arm": t.arm_id, "reason": t.reason}
            for t in source.targets
            if t.item is None
        ],
        "judge": {
            "status": "aborted",
            **(progress.judgement or {}),
            "calls": progress.judge_records,
            "usage": judge_usage(progress.judge_records),
        },
    }


def print_summary(result: dict[str, Any], stdout: TextIO) -> None:
    judgement = result["judge"]
    stdout.write(
        f"re-judged run {result['source']['run_id']} with {judgement.get('judge')}: "
        f"status {judgement['status']}, {len(result['skipped'])} skipped\n"
    )
    for skipped in result["skipped"]:
        stdout.write(f"SKIP {skipped['arm']} {skipped['case']}: {skipped['reason']}\n")
    for arm_id, metrics in judgement.get("arms", {}).items():
        stdout.write(
            f"[{arm_id}] judged {metrics['judged_runs']}, failed {metrics['failed']}, "
            f"not judged {metrics['not_judged']}\n"
            f"  design_relevance: {metrics['design_relevance']}\n"
            f"  alternative_accepted: {metrics['alternative_accepted']}\n"
        )
    usage = judgement["usage"]
    stdout.write(f"[judge] {len(judgement['calls'])} attempt(s); usage: {usage}\n")
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")
