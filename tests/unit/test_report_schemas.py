"""The model-output contracts of a report (M06 D3, D10; REA-21)."""

import json
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.llm.structured import strict_json_schema
from app.reports.schemas import CriterionResult, SynthesisOutput

MESSAGE = {"kind": "message", "alias": "M1"}
CANVAS = {"kind": "canvas_revision", "alias": "R2", "node_ids": ["n1"], "edge_ids": None}
SCORED: dict[str, Any] = {
    "criterion_id": "capacity",
    "rationale": "The candidate derived the write rate.",
    "status": "scored",
    "score": 3,
    "evidence_refs": [MESSAGE, CANVAS],
}
UNSCORED: dict[str, Any] = {**SCORED, "score": None, "evidence_refs": []}


def parse[M: BaseModel](model: type[M], data: dict[str, Any]) -> M:
    """As the gateway does: strict validation of JSON text."""
    return model.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("score", [0, 1, 2, 3, 4])
def test_a_scored_result_is_accepted(score: int) -> None:
    result = parse(CriterionResult, {**SCORED, "score": score})
    assert result.score == score
    assert [ref.alias for ref in result.evidence_refs] == ["M1", "R2"]


@pytest.mark.parametrize("status", ["not_addressed", "insufficient_evidence"])
@pytest.mark.parametrize("refs", [[], [MESSAGE]])
def test_an_unscored_result_may_have_evidence_or_not(status: str, refs: list[Any]) -> None:
    result = parse(CriterionResult, {**UNSCORED, "status": status, "evidence_refs": refs})
    assert result.score is None


def test_eight_evidence_refs_are_accepted() -> None:
    assert (
        len(parse(CriterionResult, {**SCORED, "evidence_refs": [MESSAGE] * 8}).evidence_refs) == 8
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"score": None}, "scored needs a score"),
        ({"status": "not_addressed"}, "not_addressed must not have a score"),
        ({"status": "insufficient_evidence"}, "insufficient_evidence must not have a score"),
        ({"score": 5}, "score"),
        ({"score": -1}, "score"),
        ({"score": True}, "score"),
        ({"score": 3.0}, "score"),
        ({"score": "3"}, "score"),
        ({"evidence_refs": []}, "at least one evidence ref"),
        ({"evidence_refs": [MESSAGE] * 9}, "evidence_refs"),
        ({"rationale": "x" * 601}, "rationale"),
        ({"rationale": " "}, "rationale"),
        ({"status": "partial"}, "status"),
        ({"confidence": 1}, "confidence"),
        # A message has no nodes, and an unknown kind is not evidence.
        ({"evidence_refs": [{**MESSAGE, "node_ids": ["n1"]}]}, "node_ids"),
        ({"evidence_refs": [{"kind": "lesson", "alias": "L1"}]}, "kind"),
        # Required and nullable, never missing.
        ({"evidence_refs": [{"kind": "canvas_revision", "alias": "R1"}]}, "node_ids"),
    ],
)
def test_an_inconsistent_result_is_rejected(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        parse(CriterionResult, {**SCORED, **change})


def test_the_rationale_comes_before_status_and_score() -> None:
    expected = ["criterion_id", "rationale", "status", "score", "evidence_refs"]
    assert list(CriterionResult.model_fields) == expected
    assert list(strict_json_schema(CriterionResult)["properties"]) == expected


@pytest.mark.parametrize("model", [CriterionResult, SynthesisOutput])
def test_the_schema_is_strict_with_a_plain_union(model: type[BaseModel]) -> None:
    text = json.dumps(strict_json_schema(model))  # raises when a property is not required
    for keyword in ("$ref", "$defs", "oneOf", "discriminator", '"default"'):
        assert keyword not in text
    assert "anyOf" in text


# --- Synthesis ----------------------------------------------------------------------

ITEM: dict[str, Any] = {
    "text": "Clear estimates.",
    "criterion_ids": ["capacity"],
    "evidence_refs": [MESSAGE],
}
SYNTHESIS: dict[str, Any] = {"strengths": [ITEM], "weaknesses": [], "recommendations": [ITEM]}


def test_a_synthesis_is_accepted() -> None:
    synthesis = parse(SynthesisOutput, SYNTHESIS)
    assert synthesis.strengths[0].criterion_ids == ("capacity",)
    assert synthesis.weaknesses == ()
    no_refs = {**SYNTHESIS, "weaknesses": [{**ITEM, "evidence_refs": []}]}
    assert parse(SynthesisOutput, no_refs).weaknesses[0].evidence_refs == ()


@pytest.mark.parametrize(
    "change",
    [
        {"strengths": [ITEM] * 6},
        {"strengths": [{**ITEM, "text": "x" * 401}]},
        {"strengths": [{**ITEM, "text": " "}]},
        {"strengths": [{**ITEM, "criterion_ids": []}]},
        {"strengths": [{**ITEM, "evidence_refs": [MESSAGE] * 9}]},
        {"strengths": [{**ITEM, "score": 4}]},
        {"overall_score": 90},
    ],
)
def test_an_invalid_synthesis_is_rejected(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse(SynthesisOutput, {**SYNTHESIS, **change})


def test_the_synthesis_has_no_numeric_field() -> None:
    """So synthesis cannot restate, change or invent a score."""
    types: set[str] = set()
    names: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("type"), str):
                types.add(node["type"])
            names.update(node.get("properties", {}))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(strict_json_schema(SynthesisOutput))
    assert types == {"object", "array", "string", "null"}
    assert not [n for n in names if "score" in n or "rating" in n]
