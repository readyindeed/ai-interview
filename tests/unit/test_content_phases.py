"""Phase configuration and phase hints in scenario content (REA-16, M02 D4, D5).

``scenario.yaml`` (schema version 2) carries ``phases.<id>`` with a coverage
checklist and optional ``max_turns`` / ``soft_target_s`` overrides. Every hint
in ``hints.yaml`` names the phase it may be given in. The rules are in
``docs/development/modules/interview.md``.
"""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.content.loader import CONTENT_DIR, ScenarioContentError, load_scenario
from app.content.schemas import (
    INTERVIEW_PHASES,
    ChecklistItem,
    Hints,
    PhaseConfig,
    PhaseConfigs,
)
from tests.content_fixtures import SCENARIO_ID, copy_content, scenario_folder


def _item(item_id: str = "core-functions", required: bool = True) -> dict[str, Any]:
    return {"id": item_id, "label": "Names the core functions", "required": required}


def _phases(**overrides: dict[str, Any]) -> dict[str, Any]:
    """Six valid phases, each with one required item named after the phase."""
    data: dict[str, Any] = {
        phase: {"checklist": [_item(phase.replace("_", "-"))]} for phase in INTERVIEW_PHASES
    }
    data.update(overrides)
    return data


# --- Phase ids -------------------------------------------------------------------------


def test_the_six_interview_phases_in_order() -> None:
    # M02 D1, without the terminal `completed`: content configures only phases
    # that have turns. T02's `Phase` enum is this list plus `completed`.
    assert INTERVIEW_PHASES == (
        "problem_introduction",
        "requirements_clarification",
        "capacity_estimation",
        "high_level_design",
        "deep_dive",
        "tradeoffs_wrapup",
    )


# --- Checklist -------------------------------------------------------------------------


def test_a_checklist_item_needs_an_id_a_label_and_required() -> None:
    assert ChecklistItem.model_validate(_item()).required is True
    for missing in ("id", "label", "required"):
        data = _item()
        del data[missing]
        with pytest.raises(ValidationError):
            ChecklistItem.model_validate(data)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "Core Functions"),  # not a slug
        ("label", "   "),
        ("required", "yes"),  # strict: YAML booleans only
        ("required", 1),
    ],
)
def test_a_checklist_item_rejects_bad_values(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        ChecklistItem.model_validate({**_item(), field: value})


def test_a_phase_needs_at_least_one_item_and_one_required_item() -> None:
    with pytest.raises(ValidationError):
        PhaseConfig.model_validate({"checklist": []})
    with pytest.raises(ValidationError, match="at least one required item"):
        PhaseConfig.model_validate({"checklist": [_item(required=False)]})
    config = PhaseConfig.model_validate({"checklist": [_item("a"), _item("b", required=False)]})
    assert [i.id for i in config.checklist] == ["a", "b"]
    assert config.required_ids == ("a",)


def test_checklist_ids_are_unique_within_a_phase() -> None:
    with pytest.raises(ValidationError, match="duplicate ids: a"):
        PhaseConfig.model_validate({"checklist": [_item("a"), _item("a")]})


def test_checklist_ids_are_unique_across_phases() -> None:
    clash = {"checklist": [_item("problem-introduction")]}
    with pytest.raises(ValidationError, match="duplicate ids: problem-introduction"):
        PhaseConfigs.model_validate(_phases(deep_dive=clash))


# --- Limits ----------------------------------------------------------------------------


def test_limits_are_optional_overrides() -> None:
    config = PhaseConfig.model_validate({"checklist": [_item()]})
    assert (config.max_turns, config.soft_target_s) == (None, None)
    config = PhaseConfig.model_validate(
        {"checklist": [_item()], "max_turns": 4, "soft_target_s": 240}
    )
    assert (config.max_turns, config.soft_target_s) == (4, 240)


@pytest.mark.parametrize("field", ["max_turns", "soft_target_s"])
@pytest.mark.parametrize("value", [0, -1, "4", True, 4.0])
def test_limits_must_be_positive_integers(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        PhaseConfig.model_validate({"checklist": [_item()], field: value})


# --- All six phases ---------------------------------------------------------------------


def test_every_phase_must_be_configured() -> None:
    data = _phases()
    del data["deep_dive"]
    with pytest.raises(ValidationError, match="deep_dive"):
        PhaseConfigs.model_validate(data)


@pytest.mark.parametrize("phase", ["completed", "wrap_up"])
def test_no_other_phase_can_be_configured(phase: str) -> None:
    with pytest.raises(ValidationError, match=phase):
        PhaseConfigs.model_validate(_phases(**{phase: {"checklist": [_item("x")]}}))


def test_for_phase_returns_that_phase() -> None:
    configs = PhaseConfigs.model_validate(_phases())
    for phase in INTERVIEW_PHASES:
        (item,) = configs.for_phase(phase).checklist
        assert item.id == phase.replace("_", "-")


# --- Hints -----------------------------------------------------------------------------


def test_every_hint_names_its_phase() -> None:
    hints = Hints.model_validate(
        {"hints": [{"id": "ask-about-scale", "phase": "capacity_estimation", "text": "How many?"}]}
    )
    assert hints.hints[0].phase == "capacity_estimation"
    assert hints.for_phase("capacity_estimation") == hints.hints
    assert hints.for_phase("deep_dive") == ()
    with pytest.raises(ValidationError):
        Hints.model_validate({"hints": [{"id": "x", "text": "No phase."}]})
    with pytest.raises(ValidationError):
        Hints.model_validate({"hints": [{"id": "x", "phase": "completed", "text": "Too late."}]})


def test_hints_of_a_phase_keep_the_file_order() -> None:
    hints = Hints.model_validate(
        {
            "hints": [
                {"id": "b", "phase": "deep_dive", "text": "B"},
                {"id": "x", "phase": "capacity_estimation", "text": "X"},
                {"id": "a", "phase": "deep_dive", "text": "A"},
            ]
        }
    )
    assert [h.id for h in hints.for_phase("deep_dive")] == ["b", "a"]


# --- Loading from files -------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return scenario_folder(copy_content(tmp_path))


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {path.name}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_the_url_shortener_configures_all_six_phases() -> None:
    scenario = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)
    assert scenario.meta.schema_version == 3
    for phase in INTERVIEW_PHASES:
        config = scenario.meta.phases.for_phase(phase)
        assert config.required_ids, phase
        # REA-16: url-shortener uses the D5 defaults, no overrides.
        assert (config.max_turns, config.soft_target_s) == (None, None)


def test_the_url_shortener_has_hints_for_every_phase_with_a_hint_budget() -> None:
    scenario = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)
    for phase in INTERVIEW_PHASES:
        assert scenario.hints.for_phase(phase), phase


def test_a_scenario_with_a_phase_missing_fails_to_load(folder: Path) -> None:
    text = (folder / "scenario.yaml").read_text(encoding="utf-8")
    start = text.index("  tradeoffs_wrapup:")
    (folder / "scenario.yaml").write_text(text[:start], encoding="utf-8")
    with pytest.raises(ScenarioContentError, match=r"scenario.yaml: phases.tradeoffs_wrapup"):
        load_scenario(folder)


def test_a_hint_for_an_unknown_phase_fails_to_load(folder: Path) -> None:
    _replace(folder / "hints.yaml", "phase: deep_dive", "phase: deep_dives")
    with pytest.raises(ScenarioContentError, match=r"hints.yaml: hints\.\d+\.phase"):
        load_scenario(folder)
