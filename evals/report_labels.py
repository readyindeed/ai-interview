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

from evals.experiment import describe

type LabelStatus = Literal["scored", "not_addressed", "insufficient_evidence"]
type ItemKey = tuple[str, str]  # (case id, criterion id)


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
    # A role, never a name or an e-mail address.
    labeler: str = Field(pattern=r"^developer-[1-9][0-9]*$")
    labeled_at: date

    @model_validator(mode="after")
    def _score_matches_status(self) -> Self:
        if (self.status == "scored") != (self.score is not None):
            raise ValueError("a scored label has a score; any other status has none")
        return self

    @property
    def item(self) -> LabelledItem:
        return LabelledItem(self.case, self.criterion, self.status, self.score)


def load_labels(path: Path) -> list[ReportLabel]:
    """The labels in ``path``; none when the file does not exist yet."""
    if not path.is_file():
        return []
    labels: list[ReportLabel] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            labels.append(ReportLabel.model_validate(json.loads(line)))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{number}: invalid JSON: {exc.msg}") from None
        except ValidationError as exc:
            raise ValueError(f"{path.name}:{number}: {describe(exc)}") from None
    return labels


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
