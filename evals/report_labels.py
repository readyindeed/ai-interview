"""Human labels of report cases and their agreement (M06 D16, A15; REA-79).

A label rates one rubric criterion of one case's transcript, as a developer
would score it: a status (``scored``, ``not_addressed``,
``insufficient_evidence``) and, for ``scored``, a score from 0 to 4. It
describes the case, not a run, so every run of the same dataset is compared
with the same labels, joined by case id and criterion id.

Files: ``evals/labels/report/<suite>-<split>.jsonl`` (``evals/labels/README.md``).
They are append-only: a correction is a new line with a later ``labeled_at``,
and the latest line per labeller and item counts.

**Agreement** (``agreement``) is counted over the items both sides rated:

* ``status_rate``: same status;
* ``score_exact_rate`` and ``score_within_1_rate``: over the items both sides
  scored, the same score and a score at most 1 apart.

A rate with nothing to count is ``None``, never 0. Each labeller is compared
with a run apart, and two labellers with each other on the items both labelled.

**Per-citation labels** (``EvidenceLabel``, REA-148, M06 A31) rate what the
``report_evidence_support@1`` judge rates: whether one cited item supports a
criterion result's rationale (``pass``, ``fail`` or ``uncertain``). They belong
to the outputs of one run, so they live in
``evals/labels/report_evidence/<run_id>.jsonl`` and every line names that run.
The key is the judge's: case, arm, criterion and alias. An alias cited twice in
one result (a canvas revision with other node ids, say) has one label.
"""

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from evals.experiment import REPO_ROOT, describe

LABELS_DIR = REPO_ROOT / "evals" / "labels" / "report"
EVIDENCE_LABELS_DIR = REPO_ROOT / "evals" / "labels" / "report_evidence"

type LabelStatus = Literal["scored", "not_addressed", "insufficient_evidence"]
type ItemKey = tuple[str, str]  # (case id, criterion id)
type EvidenceKey = tuple[str, str, str, str]  # (case id, arm id, criterion id, alias)

# A role, never a name or an e-mail address.
LABELER_PATTERN = r"^developer-[1-9][0-9]*$"


@dataclass(frozen=True)
class LabelledItem:
    """One criterion of one case, as a run or a labeller rated it."""

    case: str
    criterion: str
    status: str
    score: int | None

    @property
    def key(self) -> ItemKey:
        return (self.case, self.criterion)


class ReportLabel(BaseModel):
    """One line of a report labels file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case: str = Field(min_length=1)
    criterion: str = Field(min_length=1)
    status: LabelStatus
    score: Annotated[int, Field(ge=0, le=4)] | None
    note: Annotated[str, StringConstraints(max_length=300)] | None = None
    labeler: str = Field(pattern=LABELER_PATTERN)
    labeled_at: date

    @model_validator(mode="after")
    def _score_matches_status(self) -> Self:
        if (self.status == "scored") != (self.score is not None):
            raise ValueError("a scored label has a score; any other status has none")
        return self

    @property
    def item(self) -> LabelledItem:
        return LabelledItem(self.case, self.criterion, self.status, self.score)


def labels_file(suite: str, split: str) -> Path:
    """The case labels of ``suite`` on ``split``: ``report/<suite>-<split>.jsonl``."""
    return LABELS_DIR / f"{suite}-{split}.jsonl"


def _load_lines[M: BaseModel](path: Path, model: type[M]) -> list[tuple[int, M]]:
    """Each non-blank line of ``path`` as ``model``, with its line number; none when
    the file does not exist yet. An invalid line names the file and the line."""
    if not path.is_file():
        return []
    found: list[tuple[int, M]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            found.append((number, model.model_validate(json.loads(line))))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{number}: invalid JSON: {exc.msg}") from None
        except ValidationError as exc:
            raise ValueError(f"{path.name}:{number}: {describe(exc)}") from None
    return found


def load_labels(path: Path) -> list[ReportLabel]:
    """The labels in ``path``; none when the file does not exist yet."""
    return [label for _, label in _load_lines(path, ReportLabel)]


def latest_labels(labels: Sequence[ReportLabel]) -> dict[str, dict[ItemKey, LabelledItem]]:
    """Per labeller, the latest label of each item."""
    latest: dict[str, dict[ItemKey, LabelledItem]] = defaultdict(dict)
    for label in sorted(labels, key=lambda label: label.labeled_at):
        latest[label.labeler][(label.case, label.criterion)] = label.item
    return dict(latest)


def _rate(count: int, total: int) -> float | None:
    return None if total == 0 else round(count / total, 3)


def _counts(pairs: Sequence[tuple[LabelledItem, LabelledItem]]) -> dict[str, Any]:
    status = sum(1 for a, b in pairs if a.status == b.status)
    scored = [(a.score, b.score) for a, b in pairs if a.score is not None and b.score is not None]
    exact = sum(1 for a, b in scored if a == b)
    within = sum(1 for a, b in scored if abs(a - b) <= 1)
    return {
        "items": len(pairs),
        "status_agree": status,
        "status_rate": _rate(status, len(pairs)),
        "scored_pairs": len(scored),
        "score_exact": exact,
        "score_exact_rate": _rate(exact, len(scored)),
        "score_within_1": within,
        "score_within_1_rate": _rate(within, len(scored)),
    }


def agreement(
    items: Sequence[LabelledItem], labels: Mapping[ItemKey, LabelledItem]
) -> dict[str, Any]:
    """``items`` (a run's results) against ``labels``, overall and per criterion."""
    pairs = [(item, labels[item.key]) for item in items if item.key in labels]
    by_criterion: dict[str, list[tuple[LabelledItem, LabelledItem]]] = defaultdict(list)
    for pair in pairs:
        by_criterion[pair[0].criterion].append(pair)
    return {
        "all": _counts(pairs),
        "by_criterion": {name: _counts(found) for name, found in sorted(by_criterion.items())},
    }


def label_agreement(
    items: Sequence[LabelledItem], labels: Sequence[ReportLabel]
) -> dict[str, dict[str, Any]]:
    """``agreement`` with each labeller's latest labels, apart."""
    return {
        labeler: agreement(items, own) for labeler, own in sorted(latest_labels(labels).items())
    }


def labeller_agreement(labels: Sequence[ReportLabel]) -> dict[str, dict[str, Any]]:
    """Every two labellers against each other, over the items both labelled."""
    latest = latest_labels(labels)
    found: dict[str, dict[str, Any]] = {}
    for first, second in combinations(sorted(latest), 2):
        theirs = latest[second]
        pairs = [(item, theirs[key]) for key, item in latest[first].items() if key in theirs]
        found[f"{first} vs {second}"] = _counts(pairs)
    return found


def labels_summary(
    items_by_arm: Mapping[str, Sequence[LabelledItem]],
    labels: Sequence[ReportLabel],
    file: str,
) -> dict[str, Any]:
    """What a result says about labels: each arm against each labeller, or
    ``pending`` when there are no labels, and the labellers against each other."""
    arms = {
        arm: {
            "status": "measured" if labels else "pending",
            "file": file,
            "by_labeller": label_agreement(items, labels) if labels else {},
        }
        for arm, items in items_by_arm.items()
    }
    return {"arms": arms, "labellers": labeller_agreement(labels)}


class EvidenceLabel(BaseModel):
    """One line of a per-citation labels file: one cited item of one result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1)
    case: str = Field(min_length=1)
    arm: str = Field(min_length=1)
    criterion: str = Field(min_length=1)
    # A message (``M3``) or a canvas revision (``R2``), as the result cites it.
    alias: str = Field(pattern=r"^[MR][0-9]+$")
    label: Literal["pass", "fail", "uncertain"]
    note: Annotated[str, StringConstraints(max_length=300)] | None = None
    labeler: str = Field(pattern=LABELER_PATTERN)
    labeled_at: date

    @property
    def key(self) -> EvidenceKey:
        return (self.case, self.arm, self.criterion, self.alias)


def evidence_labels_file(run_id: str) -> Path:
    """The per-citation labels of one run: ``report_evidence/<run_id>.jsonl``."""
    return EVIDENCE_LABELS_DIR / f"{run_id}.jsonl"


def load_evidence_labels(path: Path) -> list[EvidenceLabel]:
    """The per-citation labels in ``path``, a file named after its run; none when it
    does not exist yet. A line that names another run is refused."""
    labels: list[EvidenceLabel] = []
    for number, label in _load_lines(path, EvidenceLabel):
        if label.run_id != path.stem:
            raise ValueError(f"{path.name}:{number}: run_id {label.run_id!r} is not the file's run")
        labels.append(label)
    return labels


def latest_evidence_labels(
    labels: Sequence[EvidenceLabel],
) -> dict[str, dict[EvidenceKey, EvidenceLabel]]:
    """Per labeller, the latest label of each cited item."""
    latest: dict[str, dict[EvidenceKey, EvidenceLabel]] = defaultdict(dict)
    for label in sorted(labels, key=lambda label: label.labeled_at):
        latest[label.labeler][label.key] = label
    return dict(latest)
