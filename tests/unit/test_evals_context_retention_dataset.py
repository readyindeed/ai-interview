"""Context-retention eval cases (M03 D15; REA-20).

Synthetic long sessions with seeded critical facts. REA-20 adds the dev cases
and their schema; the runner and experiment come with M03-T07 (REA-57). Each
case is checked here so that a seeded fact really is in the transcript, and the
fake summary that keyless runs replay really keeps it.
"""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from app.context.summaries import PhaseSummaryOutput
from evals.dataset import ContextRetentionCase, DatasetError, load_cases

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV = REPO_ROOT / "evals/datasets/workflow/context_retention/dev/cases.jsonl"


def dev_cases() -> list[ContextRetentionCase]:
    return load_cases(DEV, ContextRetentionCase)


def raw_cases() -> list[dict[str, Any]]:
    return [json.loads(line) for line in DEV.read_text(encoding="utf-8").splitlines() if line]


def test_the_dev_cases_load_and_each_seeds_several_facts() -> None:
    cases = dev_cases()
    assert len(cases) >= 3
    for case in cases:
        assert len(case.seeded_facts) >= 2, case.id
        assert len(case.phases) >= 2, case.id


def test_the_cases_are_synthetic_and_mention_no_real_session() -> None:
    for case in raw_cases():
        assert "synthetic" in case["description"].casefold(), case["id"]


def test_placeholders_become_the_stored_candidate_message_ids() -> None:
    case = dev_cases()[0]
    phase = case.phases[0]
    ids = [f"id-{n}" for n in range(len(phase.turns))]
    answer = PhaseSummaryOutput.model_validate_json(case.fake_summary_json(phase.phase, ids))
    cited = {i for f in answer.facts for i in f.evidence_message_ids}
    assert cited and cited <= set(ids)


def _broken(change: Any) -> dict[str, Any]:
    case = copy.deepcopy(raw_cases()[0])
    change(case)
    return case


def _bad_placeholder(case: dict[str, Any]) -> None:
    case["phases"][0]["fake_summary"]["facts"][0]["evidence_message_ids"] = ["$turn:99"]


def _fact_not_in_transcript(case: dict[str, Any]) -> None:
    case["seeded_facts"][0]["must_contain"] = ["NOT-IN-THE-TRANSCRIPT"]


def _fact_not_in_fake_summary(case: dict[str, Any]) -> None:
    phase = case["seeded_facts"][0]["phase"]
    for entry in case["phases"]:
        if entry["phase"] == phase:
            entry["fake_summary"]["facts"] = []


def _gap_in_phases(case: dict[str, Any]) -> None:
    del case["phases"][0]


def _invalid_fake_summary(case: dict[str, Any]) -> None:
    case["phases"][0]["fake_summary"]["summary_text"] = "s" * 1501


def _unknown_turn(case: dict[str, Any]) -> None:
    case["seeded_facts"][0]["turn"] = 99


@pytest.mark.parametrize(
    "change",
    [
        _bad_placeholder,
        _fact_not_in_transcript,
        _fact_not_in_fake_summary,
        _gap_in_phases,
        _invalid_fake_summary,
        _unknown_turn,
    ],
    ids=lambda f: f.__name__.lstrip("_"),
)
def test_a_broken_case_is_refused(change: Any, tmp_path: Path) -> None:
    path = tmp_path / "cases.jsonl"
    path.write_text(json.dumps(_broken(change)) + "\n", encoding="utf-8")
    with pytest.raises(DatasetError):
        load_cases(path, ContextRetentionCase)
