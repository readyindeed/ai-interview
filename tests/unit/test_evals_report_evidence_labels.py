"""Per-citation human labels of a report run (REA-148, M06 A31).

The ``report_evidence_support@1`` judge rates one cited item of one criterion
result. A per-citation label rates the same thing, so the two can be compared
item by item. Unlike a case label, it belongs to the outputs of one run: the
file is named after the run, and every line names that run. The key is the
judge's own: case, arm, criterion and alias.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from evals.report_labels import (
    EVIDENCE_LABELS_DIR,
    EvidenceLabel,
    latest_evidence_labels,
    load_evidence_labels,
)

RUN_ID = "20261212T124329267490Z-m06-report-single-vs-parallel-baseten-live"


def _line(**extra: object) -> dict[str, Any]:
    return {
        "run_id": RUN_ID,
        "case": "strong-full-interview",
        "arm": "parallel",
        "criterion": "scaling",
        "alias": "M12",
        "label": "pass",
        "labeler": "developer-1",
        "labeled_at": "2026-12-12",
        **extra,
    }


def _write(tmp_path: Path, *lines: dict[str, Any], name: str = RUN_ID) -> Path:
    path = tmp_path / f"{name}.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def test_the_labels_live_beside_the_case_labels() -> None:
    assert EVIDENCE_LABELS_DIR.parts[-3:] == ("evals", "labels", "report_evidence")


def test_a_label_line_loads_with_the_judge_s_key(tmp_path: Path) -> None:
    path = _write(tmp_path, _line(note="names the cache in front of the store"), _line(alias="R4"))
    first, second = load_evidence_labels(path)
    assert first.key == ("strong-full-interview", "parallel", "scaling", "M12")
    assert first.labeled_at == date(2026, 12, 12)
    assert first.note == "names the cache in front of the store"
    assert second.key[-1] == "R4"


def test_a_missing_file_has_no_labels(tmp_path: Path) -> None:
    assert load_evidence_labels(tmp_path / f"{RUN_ID}.jsonl") == []


def test_blank_lines_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / f"{RUN_ID}.jsonl"
    path.write_text(json.dumps(_line()) + "\n\n", encoding="utf-8")
    assert len(load_evidence_labels(path)) == 1


def test_a_line_of_another_run_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, _line(), _line(run_id="20261212T125103000121Z-other"))
    with pytest.raises(ValueError, match=rf"{RUN_ID}.jsonl:2: .*run_id"):
        load_evidence_labels(path)


def test_an_invalid_line_names_its_file_and_line(tmp_path: Path) -> None:
    path = tmp_path / f"{RUN_ID}.jsonl"
    path.write_text(json.dumps(_line()) + "\n{not json\n", encoding="utf-8")
    with pytest.raises(ValueError, match=rf"{RUN_ID}.jsonl:2: invalid JSON"):
        load_evidence_labels(path)


@pytest.mark.parametrize(
    "change",
    [
        {"label": "partial"},  # dropped from D16 by A15
        {"label": "supports"},
        {"alias": "message-12"},
        {"alias": ""},
        {"arm": ""},
        {"labeler": "zahid"},  # a role, never a name
        {"note": "x" * 301},
        {"verdict": "pass"},  # no extra fields
    ],
)
def test_a_label_follows_the_format(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EvidenceLabel.model_validate(_line(**change))


@pytest.mark.parametrize("label", ["pass", "fail", "uncertain"])
def test_the_verdicts_are_the_judge_s(label: str) -> None:
    assert EvidenceLabel.model_validate(_line(label=label)).label == label


def test_a_later_line_corrects_a_label_per_labeller() -> None:
    first = EvidenceLabel.model_validate(_line(label="fail", labeled_at="2026-12-12"))
    fixed = EvidenceLabel.model_validate(_line(label="pass", labeled_at="2026-12-13"))
    other = EvidenceLabel.model_validate(_line(label="uncertain", labeler="developer-2"))
    latest = latest_evidence_labels([fixed, first, other])
    key = ("strong-full-interview", "parallel", "scaling", "M12")
    assert latest == {"developer-1": {key: fixed}, "developer-2": {key: other}}
