"""``python -m evals calibrate --labels <file> [--result <file>]`` (REA-97, M07 D10, A8).

Compares human labels with what a run said, and labellers with each other. It
makes no provider call, opens no database and needs no key. There is no pass
threshold: the numbers are evidence for a human to read, with their ``n``.

**Which labels.** The folder of the labels file names its format
(``evals/labels/README.md``):

* ``report/<suite>-<split>.jsonl``: a status and a 0-4 score per case and
  criterion. Compared with the criterion results of a ``kind: "report"`` result
  of that suite and split. These rate the report model, not a judge. Built on
  the M06 agreement function (``evals.report_labels.agreement``), whose rates
  are kept as ``agreement``.
* ``canvas_grounding/<run_id>.jsonl``: the ``canvas_grounding`` judge's
  ``design_relevance`` (0-2) and ``alternative_accepted`` (pass/fail) on one run.
  Compared with that run's result or with a re-judge of it.
* ``report_evidence/<run_id>.jsonl``: the ``report_evidence_support`` judge's
  pass/fail per cited item of one judged report run.

``context_retention`` and ``response_quality`` have no label format yet, so they
are refused rather than guessed.

**What is counted**, per arm and labeller, and per pair of labellers:

* ``n``: the items both sides rated. ``uncertain`` on either side is left out
  and counted apart (it goes to human review, as in the judges' own rates).
* ``exact`` and ``exact_rate``.
* On an ordinal scale (scores 0-4, relevance 0-2): ``within_1`` and the
  **quadratic-weighted kappa**. Weights are ``(i - j)^2 / (k - 1)^2`` on the
  scale's ``k`` values: a 2-point miss costs four times a 1-point miss.
* On a nominal scale (status, pass/fail, "2 vs not 2"): **Cohen's kappa**.
* Kappa is ``(p_o - p_e) / (1 - p_e)``: agreement beyond what the two sides'
  own rating frequencies would give by chance. It is ``None`` when it is
  undefined (no pairs, or both sides always gave the same single value, so
  chance agreement is total). Rates with nothing to count are ``None``, never 0.
* ``disagreements``: every item the sides rated differently, for a human to read.

The arithmetic uses fractions, so a kappa of exactly 0 is 0, not 1e-17.
"""

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from fractions import Fraction
from itertools import combinations
from pathlib import Path
from typing import Annotated, Any, Literal, Self, TextIO

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from evals import relabel
from evals.experiment import REPO_ROOT
from evals.report_labels import (
    LABELER_PATTERN,
    EvidenceLabel,
    LabelledItem,
    ReportLabel,
    _load_lines,
    agreement,
    latest_evidence_labels,
    latest_labels,
    load_evidence_labels,
    load_labels,
)
from evals.results import _posix_relative

CALIBRATION_SCHEMA_VERSION = 1
FORMATS = ("report", "canvas_grounding", "report_evidence")
SCORE_SCALE = range(5)
RELEVANCE_SCALE = range(3)
STATUSES = ("scored", "not_addressed", "insufficient_evidence")
VERDICTS = ("pass", "fail")
UNCERTAIN = "uncertain"
FAKE_NOTE = (
    "fake results are scripted or synthetic: agreement with them says nothing about a model."
)


class CalibrationError(Exception):
    """The labels or the result cannot be calibrated. The message says why."""


# --- The formulas ------------------------------------------------------------------------------


def _rate(count: int, total: int) -> float | None:
    return None if total == 0 else round(count / total, 3)


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def cohen_kappa(
    pairs: Sequence[tuple[Hashable, Hashable]], categories: Iterable[Hashable]
) -> float | None:
    """Cohen's kappa of ``pairs`` over nominal ``categories``; ``None`` when undefined."""
    known = set(categories)
    for first, second in pairs:
        if first not in known or second not in known:
            expected = ", ".join(sorted(map(str, known)))
            raise ValueError(f"unknown category in {(first, second)!r}; expected one of {expected}")
    n = len(pairs)
    if n == 0:
        return None
    observed = Fraction(sum(1 for a, b in pairs if a == b), n)
    firsts = Counter(a for a, _ in pairs)
    seconds = Counter(b for _, b in pairs)
    chance = sum(Fraction(firsts[c], n) * Fraction(seconds[c], n) for c in known)
    if chance == 1:
        return None
    return float((observed - chance) / (1 - chance))


def quadratic_weighted_kappa(
    pairs: Sequence[tuple[int, int]], scale: Iterable[int]
) -> float | None:
    """Quadratic-weighted kappa of ``pairs`` on the ordinal ``scale``; ``None`` when undefined."""
    values = list(scale)
    index = {value: position for position, value in enumerate(values)}
    for first, second in pairs:
        if first not in index or second not in index:
            raise ValueError(f"{(first, second)!r} is outside the scale {values[0]}..{values[-1]}")
    n = len(pairs)
    if n == 0 or len(values) < 2:
        return None
    span = (len(values) - 1) ** 2

    def weight(i: int, j: int) -> Fraction:
        return Fraction((i - j) ** 2, span)

    observed = sum((weight(index[a], index[b]) for a, b in pairs), Fraction(0)) / n
    firsts = Counter(index[a] for a, _ in pairs)
    seconds = Counter(index[b] for _, b in pairs)
    expected = sum(
        (
            Fraction(firsts[i], n) * Fraction(seconds[j], n) * weight(i, j)
            for i in firsts
            for j in seconds
        ),
        Fraction(0),
    )
    if expected == 0:
        return None
    return float(1 - observed / expected)


def nominal_stats(
    pairs: Sequence[tuple[Hashable, Hashable]], categories: Iterable[Hashable]
) -> dict[str, Any]:
    exact = sum(1 for a, b in pairs if a == b)
    return {
        "n": len(pairs),
        "exact": exact,
        "exact_rate": _rate(exact, len(pairs)),
        "cohen_kappa": _rounded(cohen_kappa(pairs, categories)),
    }


def ordinal_stats(pairs: Sequence[tuple[int, int]], scale: Iterable[int]) -> dict[str, Any]:
    exact = sum(1 for a, b in pairs if a == b)
    within = sum(1 for a, b in pairs if abs(a - b) <= 1)
    return {
        "n": len(pairs),
        "exact": exact,
        "exact_rate": _rate(exact, len(pairs)),
        "within_1": within,
        "within_1_rate": _rate(within, len(pairs)),
        "quadratic_weighted_kappa": _rounded(quadratic_weighted_kappa(pairs, scale)),
    }


# --- Report case labels (status and 0-4 score) -------------------------------------------------

type ReportItems = Mapping[tuple[str, str], LabelledItem]


def _report_compare(first: ReportItems, second: ReportItems) -> dict[str, Any]:
    keys = sorted(set(first) & set(second))
    statuses = [(first[k].status, second[k].status) for k in keys]
    scores = [
        (s, t)
        for k in keys
        if (s := first[k].score) is not None and (t := second[k].score) is not None
    ]
    disagreements = [
        {
            "case": k[0],
            "criterion": k[1],
            "first": {"status": first[k].status, "score": first[k].score},
            "second": {"status": second[k].status, "score": second[k].score},
        }
        for k in keys
        if (first[k].status, first[k].score) != (second[k].status, second[k].score)
    ]
    return {
        "status": nominal_stats(statuses, STATUSES),
        "score": ordinal_stats(scores, SCORE_SCALE),
        "agreement": agreement(list(first.values()), second)["all"],
        "disagreements": disagreements,
    }


def _report(
    labels_path: Path, result_path: Path | None, root: Path
) -> tuple[list[ReportLabel], dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    labels = load_labels(labels_path)
    latest = latest_labels(labels)
    arms: dict[str, Any] = {}
    source_info = None
    if result_path is not None:
        try:
            source = relabel.load_source(result_path, repo_root=root)
        except relabel.RelabelError as exc:
            raise CalibrationError(str(exc)) from None
        expected = f"{source.suite}-{source.split}"
        if labels_path.stem != expected:
            raise CalibrationError(
                f"the result is a {expected} run; {labels_path.name} labels "
                f"{labels_path.stem}, not {expected}"
            )
        source_info = {"run_id": source.run_id, "kind": "report", "mode": source.mode}
        for arm_id, items in source.items.items():
            own = {item.key: item for item in items}
            arms[arm_id] = {
                labeller: _report_compare(own, theirs)
                for labeller, theirs in sorted(latest.items())
            }
    labellers = {
        f"{a} vs {b}": _report_compare(latest[a], latest[b])
        for a, b in combinations(sorted(latest), 2)
    }
    return labels, source_info, arms, labellers


# --- Canvas grounding judge labels (0-2 relevance, pass/fail alternative) ----------------------


class GroundingLabel(BaseModel):
    """One line of ``evals/labels/canvas_grounding/<run_id>.jsonl`` (REA-133)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1)
    case: str = Field(min_length=1)
    arm: str = Field(min_length=1)
    criterion: Literal["design_relevance", "alternative_accepted"]
    label: str
    note: Annotated[str, StringConstraints(max_length=300)] | None = None
    labeler: str = Field(pattern=LABELER_PATTERN)
    labeled_at: date

    @model_validator(mode="after")
    def _label_fits_criterion(self) -> Self:
        allowed = _grounding_values(self.criterion)
        if self.label not in allowed:
            raise ValueError(f"{self.criterion} label must be one of {', '.join(allowed)}")
        return self


def _grounding_values(criterion: str) -> tuple[str, ...]:
    if criterion == "design_relevance":
        return ("0", "1", "2", UNCERTAIN)
    return (*VERDICTS, UNCERTAIN)


type JudgeKey = tuple[str, ...]


def _decided(
    first: Mapping[JudgeKey, str], second: Mapping[JudgeKey, str]
) -> tuple[list[JudgeKey], int]:
    """Keys both sides rated, without ``uncertain``; and how many were left out for it."""
    common = sorted(set(first) & set(second))
    decided = [k for k in common if UNCERTAIN not in (first[k], second[k])]
    return decided, len(common) - len(decided)


def _grounding_compare(
    first: Mapping[JudgeKey, str], second: Mapping[JudgeKey, str]
) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for criterion in ("design_relevance", "alternative_accepted"):
        own = {k: v for k, v in first.items() if k[2] == criterion}
        theirs = {k: v for k, v in second.items() if k[2] == criterion}
        keys, uncertain = _decided(own, theirs)
        disagreements = [
            {"case": k[0], "arm": k[1], "first": own[k], "second": theirs[k]}
            for k in keys
            if own[k] != theirs[k]
        ]
        if criterion == "design_relevance":
            ratings = [(int(own[k]), int(theirs[k])) for k in keys]
            top = [(a == 2, b == 2) for a, b in ratings]
            stats = {
                **ordinal_stats(ratings, RELEVANCE_SCALE),
                "two_vs_not_two": nominal_stats(top, (True, False)),
            }
        else:
            stats = nominal_stats([(own[k], theirs[k]) for k in keys], VERDICTS)
        found[criterion] = {**stats, "uncertain": uncertain, "disagreements": disagreements}
    return found


def _read_result(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    try:
        result = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise CalibrationError(f"{path.name} is not a JSON result file") from None
    if not isinstance(result, dict):
        raise CalibrationError(f"{path.name} is not a result file")
    return result, hashlib.sha256(raw).hexdigest()


def _judge_verdicts(result: dict[str, Any], path: Path) -> list[dict[str, Any]]:
    judge = result.get("judge")
    if not isinstance(judge, dict) or not isinstance(judge.get("verdicts"), list):
        raise CalibrationError(f"{path.name} has no judge verdicts")
    verdicts: list[dict[str, Any]] = judge["verdicts"]
    return verdicts


def _grounding(
    labels_path: Path, result_path: Path | None
) -> tuple[list[GroundingLabel], dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    labels: list[GroundingLabel] = []
    for number, label in _load_lines(labels_path, GroundingLabel):
        if label.run_id != labels_path.stem:
            raise CalibrationError(
                f"{labels_path.name}:{number}: run_id {label.run_id!r} is not the file's run"
            )
        labels.append(label)
    latest: dict[str, dict[JudgeKey, str]] = defaultdict(dict)
    for label in sorted(labels, key=lambda label: label.labeled_at):
        latest[label.labeler][(label.case, label.arm, label.criterion)] = label.label
    arms: dict[str, Any] = {}
    source_info = None
    if result_path is not None:
        result, sha = _read_result(result_path)
        kind = result.get("kind")
        if kind == "canvas_grounding":
            run_id = result.get("run_id")
        elif kind == "canvas_grounding_rejudge":
            run_id = (result.get("source") or {}).get("run_id")
        else:
            raise CalibrationError(f"{result_path.name} is not a canvas grounding result")
        if run_id != labels_path.stem:
            raise CalibrationError(
                f"{labels_path.name} labels run {labels_path.stem}; the result is of run {run_id}"
            )
        judged: dict[JudgeKey, str] = {}
        try:
            for record in _judge_verdicts(result, result_path):
                for verdict in record["verdicts"]:
                    judged[(record["case"], record["arm"], verdict["criterion"])] = str(
                        verdict["rating"]
                    )
        except KeyError, TypeError:
            raise CalibrationError(f"{result_path.name} has incomplete judge verdicts") from None
        source_info = {
            "run_id": result.get("run_id"),
            "kind": kind,
            "mode": result.get("mode"),
            "judge": result["judge"].get("judge"),
            "sha256": sha,
        }
        for arm_id in sorted({k[1] for k in judged}):
            own = {k: v for k, v in judged.items() if k[1] == arm_id}
            arms[arm_id] = {
                labeller: _grounding_compare(own, theirs)
                for labeller, theirs in sorted(latest.items())
            }
    labellers = {
        f"{a} vs {b}": _grounding_compare(latest[a], latest[b])
        for a, b in combinations(sorted(latest), 2)
    }
    return labels, source_info, arms, labellers


# --- Report evidence judge labels (pass/fail per cited item) -----------------------------------


def _evidence_compare(
    first: Mapping[JudgeKey, str], second: Mapping[JudgeKey, str]
) -> dict[str, Any]:
    keys, uncertain = _decided(first, second)
    return {
        "support": nominal_stats([(first[k], second[k]) for k in keys], VERDICTS),
        "uncertain": uncertain,
        "disagreements": [
            {
                "case": k[0],
                "arm": k[1],
                "criterion": k[2],
                "alias": k[3],
                "first": first[k],
                "second": second[k],
            }
            for k in keys
            if first[k] != second[k]
        ],
    }


def _evidence(
    labels_path: Path, result_path: Path | None
) -> tuple[list[EvidenceLabel], dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    labels = load_evidence_labels(labels_path)
    latest: dict[str, dict[JudgeKey, str]] = {
        labeller: {key: str(label.label) for key, label in found.items()}
        for labeller, found in latest_evidence_labels(labels).items()
    }
    arms: dict[str, Any] = {}
    source_info = None
    if result_path is not None:
        result, sha = _read_result(result_path)
        if result.get("kind") != "report":
            raise CalibrationError(f"{result_path.name} is not a report result")
        if result.get("run_id") != labels_path.stem:
            raise CalibrationError(
                f"{labels_path.name} labels run {labels_path.stem}; "
                f"the result is of run {result.get('run_id')}"
            )
        try:
            judged: dict[JudgeKey, str] = {
                (v["case"], v["arm"], v["criterion"], v["alias"]): str(v["verdict"])
                for v in _judge_verdicts(result, result_path)
            }
        except KeyError, TypeError:
            raise CalibrationError(f"{result_path.name} has incomplete judge verdicts") from None
        source_info = {
            "run_id": result.get("run_id"),
            "kind": "report",
            "mode": result.get("mode"),
            "judge": result["judge"].get("judge"),
            "sha256": sha,
        }
        for arm_id in sorted({k[1] for k in judged}):
            own = {k: v for k, v in judged.items() if k[1] == arm_id}
            arms[arm_id] = {
                labeller: _evidence_compare(own, theirs)
                for labeller, theirs in sorted(latest.items())
            }
    labellers = {
        f"{a} vs {b}": _evidence_compare(latest[a], latest[b])
        for a, b in combinations(sorted(latest), 2)
    }
    return labels, source_info, arms, labellers


# --- The command -------------------------------------------------------------------------------


def label_format(labels_path: Path) -> str:
    """The format of a labels file, from its folder; refuses one without a format."""
    folder = labels_path.parent.name
    if folder not in FORMATS:
        raise CalibrationError(
            f"no calibration format for labels in {folder}/; expected one of {', '.join(FORMATS)}"
        )
    return folder


def calibrate(
    labels_path: Path,
    result_path: Path | None = None,
    *,
    repo_root: Path | None = None,
    created_at: datetime | None = None,
) -> dict[str, Any]:
    """The calibration of ``labels_path`` against ``result_path`` (or labellers only)."""
    root = REPO_ROOT if repo_root is None else repo_root
    created = created_at or datetime.now(UTC)
    fmt = label_format(labels_path)
    if not labels_path.is_file():
        raise CalibrationError(f"{labels_path} does not exist")
    loaded: Sequence[BaseModel]
    try:
        if fmt == "report":
            loaded, source, arms, labellers = _report(labels_path, result_path, root)
        elif fmt == "canvas_grounding":
            loaded, source, arms, labellers = _grounding(labels_path, result_path)
        else:
            loaded, source, arms, labellers = _evidence(labels_path, result_path)
    except ValueError as exc:
        # An invalid label line (``_load_lines``) or a value outside a scale.
        raise CalibrationError(str(exc)) from None
    if result_path is not None and source is not None:
        source["file"] = _posix_relative(result_path.resolve(), root.resolve())
    return {
        "schema_version": CALIBRATION_SCHEMA_VERSION,
        "kind": "calibration",
        "run_id": f"{created:%Y%m%dT%H%M%S%fZ}-calibration-{labels_path.stem}",
        "created_at": created.isoformat(),
        "labels": {
            "file": _posix_relative(labels_path.resolve(), root.resolve()),
            "format": fmt,
            "sha256": hashlib.sha256(labels_path.read_bytes()).hexdigest(),
            "lines": len(loaded),
        },
        "against_result": source,
        "note": FAKE_NOTE if source is not None and source.get("mode") == "fake" else None,
        "threshold": None,
        "arms": arms,
        "labellers": labellers,
    }


def _short(stats: Mapping[str, Any]) -> str:
    parts = [f"n {stats['n']}", f"exact {_text(stats['exact_rate'])}"]
    if "within_1_rate" in stats:
        parts.append(f"within 1 {_text(stats['within_1_rate'])}")
        parts.append(f"QWK {_text(stats['quadratic_weighted_kappa'])}")
    else:
        parts.append(f"kappa {_text(stats['cohen_kappa'])}")
    return ", ".join(parts)


def _text(value: float | None) -> str:
    return "n/a" if value is None else str(value)


def _lines(found: Mapping[str, Any]) -> list[str]:
    """One line per measure of one comparison, with its disagreement count."""
    lines = []
    for name, stats in found.items():
        if not isinstance(stats, dict) or "n" not in stats:
            continue
        extra = f", uncertain {stats['uncertain']}" if "uncertain" in stats else ""
        lines.append(f"{name}: {_short(stats)}{extra}")
    if "disagreements" in found:
        lines.append(f"disagreements: {len(found['disagreements'])}")
    for name, stats in found.items():
        if isinstance(stats, dict) and "disagreements" in stats:
            lines.append(f"{name} disagreements: {len(stats['disagreements'])}")
    return lines


def print_summary(result: Mapping[str, Any], stdout: TextIO) -> None:
    labels = result["labels"]
    stdout.write(f"labels: {labels['file']} ({labels['format']}, {labels['lines']} line(s))\n")
    source = result["against_result"]
    stdout.write(
        f"against: run {source['run_id']} ({source['kind']}, {source['mode']})\n"
        if source
        else "against: labellers only (no --result)\n"
    )
    for arm_id, by_labeller in result["arms"].items():
        for labeller, found in by_labeller.items():
            stdout.write(f"[{arm_id} vs {labeller}]\n")
            for line in _lines(found):
                stdout.write(f"    {line}\n")
    for pair, found in result["labellers"].items():
        stdout.write(f"[{pair}]\n")
        for line in _lines(found):
            stdout.write(f"    {line}\n")
    stdout.write("no pass threshold: read n and the disagreement list before relying on a judge\n")
    if result["note"]:
        stdout.write(f"note: {result['note']}\n")
