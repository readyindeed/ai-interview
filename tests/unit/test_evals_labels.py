"""Human label files (``evals/labels/``, REA-133, REA-136, REA-148).

Every line follows ``evals/labels/README.md``. A labeller is a role, never a
name. Within a run, every labeller labels the same items, so their agreement
can be counted item by item.
"""

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.content.loader import load_catalog
from evals.dataset import CanvasGroundingCase, ReportCase, ReportCriterionCase, load_cases
from evals.experiment import REPO_ROOT
from evals.report_labels import labels_file, latest_labels, load_labels

LABELS = REPO_ROOT / "evals/labels"
DEV = REPO_ROOT / "evals/datasets/component/canvas_grounding/dev/cases.jsonl"
GROUNDING_FILES = sorted((LABELS / "canvas_grounding").glob("*.jsonl"))
DEV_LIVE_RUN = "20261209T084134284513Z-m04-canvas-grounding-baseten-live"

FIELDS = {"run_id", "case", "arm", "criterion", "label", "labeler", "labeled_at"}
LABELS_BY_CRITERION = {
    "design_relevance": {"0", "1", "2", "uncertain"},
    "alternative_accepted": {"pass", "fail", "uncertain"},
}
ROLE = re.compile(r"^developer-[1-9][0-9]*$")


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _latest(lines: list[dict[str, Any]]) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    """A correction is a later line (README): the latest line per labeller and item."""
    latest: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for line in sorted(lines, key=lambda line: line["labeled_at"]):
        latest[(line["labeler"], line["case"], line["arm"], line["criterion"])] = line
    return latest


def test_there_are_grounding_labels() -> None:
    assert [path.stem for path in GROUNDING_FILES] == [DEV_LIVE_RUN]


@pytest.mark.parametrize("path", GROUNDING_FILES, ids=lambda path: path.stem)
def test_every_grounding_label_follows_the_format(path: Path) -> None:
    cases = {case.id: case for case in load_cases(DEV, CanvasGroundingCase)}
    for line in _lines(path):
        assert FIELDS <= set(line) <= FIELDS | {"note"}, line
        assert line["run_id"] == path.stem
        assert line["case"] in cases, line["case"]
        assert line["arm"] == "decision"
        assert line["label"] in LABELS_BY_CRITERION[line["criterion"]], line
        if line["criterion"] == "alternative_accepted":
            assert cases[line["case"]].family == "valid_alternative", line["case"]
        assert ROLE.match(line["labeler"]), line["labeler"]
        date.fromisoformat(line["labeled_at"])
        assert len(line.get("note", "")) <= 300


@pytest.mark.parametrize("path", GROUNDING_FILES, ids=lambda path: path.stem)
def test_every_labeller_labels_the_same_items(path: Path) -> None:
    by_labeller: dict[str, set[tuple[str, str, str]]] = {}
    for labeller, case, arm, criterion in _latest(_lines(path)):
        by_labeller.setdefault(labeller, set()).add((case, arm, criterion))
    items = list(by_labeller.values())
    assert all(labelled == items[0] for labelled in items), sorted(by_labeller)


def test_the_dev_run_has_two_labellers() -> None:
    # REA-136: a second developer labelled the REA-133 dev run blind.
    lines = _lines(LABELS / "canvas_grounding" / f"{DEV_LIVE_RUN}.jsonl")
    assert {line["labeler"] for line in lines} == {"developer-1", "developer-2"}
    items = {(case, criterion) for _, case, _, criterion in _latest(lines)}
    # 11 completed decisions; two of them are valid alternatives.
    assert sum(1 for _, criterion in items if criterion == "design_relevance") == 11
    assert sum(1 for _, criterion in items if criterion == "alternative_accepted") == 2


# Case labels of the report suites (REA-79 format, labelled in REA-148). A label
# describes a case, not a run: one line per case and criterion of the dataset.
REPORT_DATASETS = {
    "report_criterion": (
        REPO_ROOT / "evals/datasets/component/report_criterion/dev/cases.jsonl",
        ReportCriterionCase,
    ),
    "report": (REPO_ROOT / "evals/datasets/workflow/report/dev/cases.jsonl", ReportCase),
}


def _report_dev_items(suite: str) -> set[tuple[str, str]]:
    """Every (case, criterion) of a suite's dev set: a criterion case's one criterion,
    a workflow case's every rubric criterion."""
    path, model = REPORT_DATASETS[suite]
    catalog = load_catalog()
    items: set[tuple[str, str]] = set()
    for case in load_cases(path, model):
        if isinstance(case, ReportCriterionCase):
            items.add((case.id, case.criterion_id))
            continue
        scenario = catalog.get(case.scenario_id)
        assert scenario is not None, case.scenario_id
        items |= {(case.id, criterion.id) for criterion in scenario.rubric.criteria}
    return items


@pytest.mark.parametrize("suite", sorted(REPORT_DATASETS))
def test_every_report_dev_item_is_labelled(suite: str) -> None:
    labels = load_labels(labels_file(suite, "dev"))  # validates every line
    latest = latest_labels(labels)
    assert set(latest) == {"developer-1"}, sorted(latest)
    expected = _report_dev_items(suite)
    for labeller, items in latest.items():
        assert set(items) == expected, (labeller, sorted(set(items) ^ expected))


def test_the_report_dev_sets_have_43_items() -> None:
    # 13 criterion cases, and 5 workflow cases times the 6 url-shortener criteria.
    assert len(_report_dev_items("report_criterion")) == 13
    assert len(_report_dev_items("report")) == 30


def test_the_insufficient_scaling_case_is_labelled_insufficient_evidence() -> None:
    # REA-148: the labeller's answer to the REA-145 status question. Deep Dive was
    # reached, but the candidate's only message there ends the interview.
    latest = latest_labels(load_labels(labels_file("report_criterion", "dev")))
    label = latest["developer-1"][("insufficient-scaling-stopped-at-deep-dive", "scaling")]
    assert (label.status, label.score) == ("insufficient_evidence", None)
