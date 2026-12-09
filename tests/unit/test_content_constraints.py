"""The scenario constraint catalog (M05 D9; REA-63).

``scenario.yaml`` may list ``constraints:``: predefined events the decision
model can introduce in Deep Dive with ``add_constraint``. A missing key is an
empty catalog, so scenarios written before M05 still load.
"""

from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from pydantic import StringConstraints, ValidationError

from app.content.loader import CONTENT_DIR, ScenarioContentError, load_scenario
from app.content.schemas import (
    CONSTRAINT_ID_PATTERN,
    MAX_CONSTRAINT_CANDIDATE_TEXT_CHARS,
    MAX_CONSTRAINT_INTERVIEWER_NOTE_CHARS,
    MAX_CONSTRAINT_TITLE_CHARS,
    ScenarioConstraint,
    ScenarioMeta,
)
from app.interview.tools.contracts import ConstraintId
from tests.content_fixtures import SCENARIO_ID, copy_content, scenario_folder


def _constraint(constraint_id: str = "traffic-surge", **fields: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": constraint_id,
        "title": "Traffic surge",
        "candidate_text": "Traffic is now ten times higher.",
        "interviewer_note": "Look for caching and load shedding.",
    }
    data.update(fields)
    return data


def _meta(constraints: list[dict[str, Any]] | None) -> dict[str, Any]:
    """The real ``url-shortener`` metadata with ``constraints`` replaced (or removed)."""
    data: dict[str, Any] = yaml.safe_load(
        (CONTENT_DIR / "scenarios" / SCENARIO_ID / "scenario.yaml").read_text(encoding="utf-8")
    )
    data.pop("constraints", None)
    if constraints is not None:
        data["constraints"] = constraints
    return data


# --- One constraint ---------------------------------------------------------------------


def test_a_constraint_has_an_id_title_candidate_text_and_interviewer_note() -> None:
    constraint = ScenarioConstraint.model_validate(_constraint())
    assert constraint.id == "traffic-surge"
    assert constraint.related_checklist_ids == ()
    for missing in ("id", "title", "candidate_text", "interviewer_note"):
        data = _constraint()
        del data[missing]
        with pytest.raises(ValidationError):
            ScenarioConstraint.model_validate(data)


@pytest.mark.parametrize(
    "constraint_id",
    ["Traffic", "traffic surge", "trafik-é", "a" * 65, "", "traffic.surge", "trafﬁc"],
)
def test_a_constraint_id_must_match_the_d9_pattern(constraint_id: str) -> None:
    with pytest.raises(ValidationError):
        ScenarioConstraint.model_validate(_constraint(constraint_id))


@pytest.mark.parametrize("constraint_id", ["a", "traffic_surge-2", "0", "a" * 64, "-_"])
def test_a_constraint_id_accepts_the_d9_alphabet(constraint_id: str) -> None:
    assert ScenarioConstraint.model_validate(_constraint(constraint_id)).id == constraint_id


def test_the_content_and_tool_id_patterns_are_the_same() -> None:
    # The content module does not import the interview module; the tool argument
    # uses the same rule, so an id the catalog accepts is one the tool accepts.
    [tool_rule] = [m for m in get_args(ConstraintId)[1:] if isinstance(m, StringConstraints)]
    assert CONSTRAINT_ID_PATTERN == tool_rule.pattern == r"^[a-z0-9_-]{1,64}$"


@pytest.mark.parametrize(
    ("field", "limit"),
    [
        ("title", MAX_CONSTRAINT_TITLE_CHARS),
        ("candidate_text", MAX_CONSTRAINT_CANDIDATE_TEXT_CHARS),
        ("interviewer_note", MAX_CONSTRAINT_INTERVIEWER_NOTE_CHARS),
    ],
)
def test_constraint_texts_have_the_d9_length_limits(field: str, limit: int) -> None:
    assert (field, limit) in {
        ("title", 80),
        ("candidate_text", 600),
        ("interviewer_note", 400),
    }
    assert ScenarioConstraint.model_validate(_constraint(**{field: "x" * limit}))
    with pytest.raises(ValidationError):
        ScenarioConstraint.model_validate(_constraint(**{field: "x" * (limit + 1)}))
    with pytest.raises(ValidationError):
        ScenarioConstraint.model_validate(_constraint(**{field: "   "}))


def test_a_constraint_rejects_unknown_fields_and_repeated_checklist_ids() -> None:
    with pytest.raises(ValidationError):
        ScenarioConstraint.model_validate(_constraint(severity="high"))
    with pytest.raises(ValidationError):
        ScenarioConstraint.model_validate(_constraint(related_checklist_ids=["caching", "caching"]))


# --- The catalog in scenario.yaml ---------------------------------------------------------


def test_a_scenario_without_constraints_has_an_empty_catalog() -> None:
    assert ScenarioMeta.model_validate(_meta(None)).constraints == ()
    assert ScenarioMeta.model_validate(_meta([])).constraints == ()


def test_constraint_ids_are_unique_in_a_scenario() -> None:
    with pytest.raises(ValidationError, match="duplicate ids: traffic-surge"):
        ScenarioMeta.model_validate(_meta([_constraint(), _constraint(title="Again")]))


def test_related_checklist_ids_must_exist_in_the_scenario() -> None:
    known = _constraint(related_checklist_ids=["caching", "failure-handling"])
    assert ScenarioMeta.model_validate(_meta([known])).constraints[0].related_checklist_ids == (
        "caching",
        "failure-handling",
    )
    unknown = _constraint(related_checklist_ids=["caching", "no-such-item"])
    with pytest.raises(ValidationError, match="unknown checklist ids: no-such-item"):
        ScenarioMeta.model_validate(_meta([unknown]))


def test_the_loader_refuses_a_bad_catalog_and_names_the_file(tmp_path: Path) -> None:
    folder = scenario_folder(copy_content(tmp_path))
    data = _meta([_constraint("Bad Id")])
    (folder / "scenario.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ScenarioContentError, match=r"scenario\.yaml: constraints\.0\.id"):
        load_scenario(folder)


def test_a_scenario_file_without_the_key_still_loads(tmp_path: Path) -> None:
    folder = scenario_folder(copy_content(tmp_path))
    (folder / "scenario.yaml").write_text(yaml.safe_dump(_meta(None)), encoding="utf-8")
    assert load_scenario(folder).meta.constraints == ()


def test_url_shortener_has_at_least_two_constraints() -> None:
    """M05 D9: original constraints for Deep Dive (content reviewed by a human)."""
    meta = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID).meta
    assert len(meta.constraints) >= 2
    assert {c.id for c in meta.constraints} >= {"viral-traffic-surge", "regional-outage"}
