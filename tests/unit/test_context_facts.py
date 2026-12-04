"""Fact validation of a phase summary (M03 D6, A4; REA-20).

The summary call cites evidence as message id strings. Only the candidate
messages the call actually saw are valid evidence: any other id is removed, and
a fact left with no valid id is dropped and counted. The backend never invents
or repairs a fact.
"""

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from app.context.facts import FactOutput, validate_facts


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


SEEN = frozenset({_id(1), _id(2)})


def fact(*ids: str, statement: str = "100 million new links a month.", **extra: Any) -> FactOutput:
    values: dict[str, Any] = {
        "kind": "estimate",
        "statement": statement,
        "value": 100_000_000,
        "evidence_message_ids": list(ids),
    }
    values.update(extra)
    return FactOutput.model_validate(values)


def test_a_fact_citing_only_seen_messages_is_kept_as_it_is() -> None:
    result = validate_facts([fact(str(_id(1)), str(_id(2)))], seen=SEEN)
    assert result.dropped == 0
    (kept,) = result.kept
    assert kept.kind == "estimate"
    assert kept.statement == "100 million new links a month."
    assert kept.value == 100_000_000
    assert kept.evidence_message_ids == (_id(1), _id(2))


def test_unseen_ids_are_removed_and_the_fact_kept_with_the_rest() -> None:
    other = str(uuid.uuid4())
    result = validate_facts([fact(other, str(_id(2)), "not-an-id")], seen=SEEN)
    assert result.dropped == 0
    assert result.kept[0].evidence_message_ids == (_id(2),)


def test_a_fact_left_without_a_valid_id_is_dropped_and_counted() -> None:
    result = validate_facts(
        [
            fact(str(uuid.uuid4()), statement="Cites another phase."),
            fact(str(_id(1)), statement="Cites this phase."),
            fact("$current", "", statement="Cites nothing real."),
        ],
        seen=SEEN,
    )
    assert [f.statement for f in result.kept] == ["Cites this phase."]
    assert result.dropped == 2


def test_ids_are_compared_as_uuids_and_repeated_ids_kept_once() -> None:
    upper = str(_id(1)).upper()
    result = validate_facts([fact(upper, str(_id(1)), str(_id(2)))], seen=SEEN)
    assert result.kept[0].evidence_message_ids == (_id(1), _id(2))


def test_order_of_facts_is_kept() -> None:
    statements = [f"Fact {n}." for n in range(5)]
    result = validate_facts([fact(str(_id(1)), statement=s) for s in statements], seen=SEEN)
    assert [f.statement for f in result.kept] == statements


def test_nothing_seen_drops_every_fact() -> None:
    result = validate_facts([fact(str(_id(1)))], seen=frozenset())
    assert (result.kept, result.dropped) == ((), 1)


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "opinion"},
        {"statement": ""},
        {"statement": "x" * 301},
        {"evidence_message_ids": []},
        {"value": {"links": 1}},  # strict output: a scalar or null (approved for REA-20)
        {"value": True},
        {"extra": 1},
    ],
)
def test_the_output_fact_is_strict(overrides: dict[str, Any]) -> None:
    values: dict[str, Any] = {
        "kind": "estimate",
        "statement": "s",
        "value": None,
        "evidence_message_ids": [str(_id(1))],
    }
    values.update(overrides)
    with pytest.raises(ValidationError):
        FactOutput.model_validate(values)


@pytest.mark.parametrize("value", [None, 3, 2.5, "100:1"])
def test_the_output_value_is_a_number_a_string_or_null(value: object) -> None:
    assert fact(str(_id(1)), value=value).value == value
