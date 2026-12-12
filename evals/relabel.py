"""Compares a stored report result with the current case labels (REA-148).

``python -m evals relabel <result.json>`` reads a ``kind: "report"`` result and
the labels of its suite and split (``evals/labels/report/<suite>-<split>.jsonl``),
and writes the label agreement again. It makes no provider call, opens no
database and needs no key.

**Why it can.** A case label describes the case, not a run (``evals/labels/README.md``):
what a careful reviewer concludes from the transcript and the canvas. Every
run of the same dataset is compared with the same labels, so labels written
after a paid run can be compared with that run's stored results. Without this
command they would wait for the next paid run, which would make new results.

**What it refuses.** A file that is not a report result of a known schema
version, or whose dataset changed since the run (its SHA-256 differs): the
labels describe the current cases, so a changed dataset would compare results
of other cases. A missing field refuses the file instead of raising a traceback.

**What it writes.** Its own result file, ``kind: "report_relabel"``, which names
the source run and the SHA-256 of the source file and of the labels file. The
source file is only read; its checks, usage, arm agreement and judge stay
where they are. Agreement is the run's: the same functions
(``evals.report_labels.labels_summary``) over the same items (every result of
every run that was not skipped, a failed job's included).
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from evals.experiment import REPO_ROOT
from evals.report import REPORT_SCHEMA_VERSION
from evals.report_labels import LabelledItem, ReportLabel, labels_summary
from evals.results import _posix_relative

RELABEL_SCHEMA_VERSION = 1
SPLITS = ("dev", "heldout")
FAKE_NOTE = "fake results are scripted: their agreement with the labels says nothing about a model."


class RelabelError(Exception):
    """The stored result cannot be compared with the labels. The message says why."""


@dataclass(frozen=True)
class Source:
    """A stored report result: each arm's criterion results, as labels join them."""

    path: Path
    sha256: str
    run_id: str
    experiment_id: str
    suite: str
    split: str
    mode: str
    items: dict[str, list[LabelledItem]]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_source(path: Path, *, repo_root: Path | None = None) -> Source:
    """The result stored at ``path``. Raises ``RelabelError`` when it is not a report
    result on the current dataset. ``repo_root`` resolves the dataset path."""
    root = REPO_ROOT if repo_root is None else repo_root
    raw = path.read_bytes()
    try:
        result = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise RelabelError(f"{path.name} is not a JSON result file") from None
    if not isinstance(result, dict) or result.get("kind") != "report":
        raise RelabelError(f"{path.name} is not a report result")
    if result.get("schema_version") != REPORT_SCHEMA_VERSION:
        raise RelabelError(f"unsupported result schema version {result.get('schema_version')!r}")
    try:
        return _source(path, _sha256(raw), result, root)
    except KeyError, TypeError, AttributeError:
        raise RelabelError(f"{path.name} is an incomplete report result") from None


def _source(path: Path, sha256: str, result: dict[str, Any], root: Path) -> Source:
    if result["split"] not in SPLITS:
        raise RelabelError(f"unknown split {result['split']!r}")
    stored = result["versions"]["dataset"]
    dataset = root / stored["path"]
    if not dataset.is_file():
        raise RelabelError(f"the run's dataset {stored['path']} does not exist")
    if _sha256(dataset.read_bytes()) != stored["sha256"]:
        raise RelabelError("the dataset changed since the run: its SHA-256 differs")
    items: dict[str, list[LabelledItem]] = {arm["id"]: [] for arm in result["experiment"]["arms"]}
    for case in result["cases"]:
        if case["arm"] not in items:
            raise RelabelError(f"case {case['id']!r} names an arm the experiment does not have")
        if case["skipped"] is not None:
            continue
        items[case["arm"]].extend(
            LabelledItem(case["id"], r["criterion_id"], r["status"], r["score"])
            for r in case["results"]
        )
    return Source(
        path=path,
        sha256=sha256,
        run_id=str(result["run_id"]),
        experiment_id=str(result["experiment"]["id"]),
        suite=str(result["suite"]),
        split=result["split"],
        mode=str(result["mode"]),
        items=items,
    )


def build_relabel_result(
    source: Source,
    *,
    labels_path: Path,
    labels: Sequence[ReportLabel],
    created_at: datetime,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    root = (REPO_ROOT if repo_root is None else repo_root).resolve()
    labels_file = _posix_relative(labels_path.resolve(), root)
    summary = labels_summary(source.items, labels, labels_file)
    return {
        "schema_version": RELABEL_SCHEMA_VERSION,
        "kind": "report_relabel",
        "run_id": f"{created_at:%Y%m%dT%H%M%S%fZ}-{source.experiment_id}-relabel",
        "created_at": created_at.isoformat(),
        "source": {
            "run_id": source.run_id,
            "file": _posix_relative(source.path.resolve(), root),
            "sha256": source.sha256,
        },
        "suite": source.suite,
        "split": source.split,
        "mode": source.mode,
        "note": FAKE_NOTE if source.mode == "fake" else None,
        "labels": {
            "file": labels_file,
            "sha256": _sha256(labels_path.read_bytes()) if labels_path.is_file() else None,
            "lines": len(labels),
        },
        "arms": summary["arms"],
        "labellers": summary["labellers"],
    }


def _rate(value: float | None) -> str:
    return "n/a" if value is None else str(value)


def print_summary(result: dict[str, Any], stdout: TextIO) -> None:
    stdout.write(
        f"labels of run {result['source']['run_id']} ({result['suite']}, {result['split']}): "
        f"{result['labels']['lines']} line(s) in {result['labels']['file']}\n"
    )
    for arm_id, found in result["arms"].items():
        stdout.write(f"[{arm_id}] labels: {found['status']}\n")
        for labeller, agreement in found["by_labeller"].items():
            overall = agreement["all"]
            stdout.write(
                f"    {labeller}: status {_rate(overall['status_rate'])}, score exact "
                f"{_rate(overall['score_exact_rate'])}, within 1 "
                f"{_rate(overall['score_within_1_rate'])} over {overall['items']} item(s)\n"
            )
    for pair, overall in result["labellers"].items():
        stdout.write(
            f"[{pair}] status {_rate(overall['status_rate'])}, score exact "
            f"{_rate(overall['score_exact_rate'])} over {overall['items']} item(s)\n"
        )
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")
