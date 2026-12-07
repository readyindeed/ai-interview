"""Context shapes and the stored schemas (M03 D1, D6, D10, D13; REA-18)."""

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from app.context.budget import ContextMeta
from app.context.facts import StructuredFact
from app.context.models import ContextItem, ContextPack, Priority
from app.context.summaries import PhaseSummaryContent
from app.observability.llm_calls import estimate_error_ratio


def item(item_id: str = "a", **overrides: Any) -> ContextItem:
    values: dict[str, Any] = {
        "id": item_id,
        "priority": Priority.P0,
        "role": "system",
        "content": "text",
        "trusted": True,
        "source": "problem",
    }
    values.update(overrides)
    return ContextItem(**values)


def test_priorities_order_from_p0_to_p5() -> None:
    assert sorted(Priority, reverse=True) == [
        Priority.P5,
        Priority.P4,
        Priority.P3,
        Priority.P2,
        Priority.P1,
        Priority.P0,
    ]


def test_a_pack_refuses_duplicate_item_ids() -> None:
    with pytest.raises(ValidationError, match="unique"):
        ContextPack(task="decision", policy_version="decision-context@1", items=(item(), item()))


def test_items_and_packs_are_frozen() -> None:
    pack = ContextPack(task="decision", policy_version="p@1", items=(item(),))
    with pytest.raises(ValidationError):
        pack.items[0].content = "changed"  # type: ignore[misc]


@pytest.mark.parametrize("overrides", [{"role": "tool"}, {"id": ""}, {"source": ""}, {"extra": 1}])
def test_an_item_refuses_invalid_fields(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        item(**overrides)


def fact(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "kind": "estimate",
        "statement": "100 million new links a month.",
        "value": {"links_per_month": 100_000_000},
        "evidence_message_ids": [str(uuid.uuid4())],
    }
    values.update(overrides)
    return values


def test_a_summary_round_trips_through_json_with_its_schema_version() -> None:
    content = PhaseSummaryContent.model_validate({"summary_text": "s", "facts": [fact()]})
    dumped = content.model_dump(mode="json")
    assert dumped["schema_version"] == 1
    assert PhaseSummaryContent.model_validate(dumped) == content


@pytest.mark.parametrize(
    "data",
    [
        {"summary_text": "x" * 1501},
        {"summary_text": "s", "facts": [fact()] * 21},
        {"summary_text": "s", "facts": [fact(statement="x" * 301)]},
        {"summary_text": "s", "facts": [fact(evidence_message_ids=[])]},
        {"summary_text": "s", "facts": [fact(kind="opinion")]},
        {"summary_text": "s", "schema_version": 2},
    ],
)
def test_a_summary_enforces_the_d6_limits(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PhaseSummaryContent.model_validate(data)


def test_a_fact_value_may_be_null() -> None:
    assert StructuredFact.model_validate(fact(value=None)).value is None


def meta(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "policy_version": "decision-context@1",
        "W": 128_000,
        "R": 1024,
        "m": 0.1,
        "input_budget": 24_000,
        "estimated_input_tokens": 3_000,
        "estimator": "litellm_local",
        "tokenizer_fallback": False,
        "items": [{"item_id": "knowledge", "priority": 1, "tokens": 900, "action": "kept"}],
    }
    values.update(overrides)
    return values


def test_context_meta_uses_the_d13_keys_and_a_schema_version() -> None:
    dumped = ContextMeta.model_validate(meta()).model_dump(mode="json")
    assert set(dumped) == {
        "schema_version",
        "policy_version",
        "W",
        "R",
        "m",
        "input_budget",
        "estimated_input_tokens",
        "estimator",
        "tokenizer_fallback",
        "items",
        # Filled per attempt by the recorder (REA-31); null until then.
        "estimate_error_ratio",
        # M04 D12 (REA-75): e.g. canvas_projection_degraded; empty by default.
        "events",
    }
    assert dumped["schema_version"] == 1
    assert dumped["estimate_error_ratio"] is None
    assert dumped["items"][0] == {
        "item_id": "knowledge",
        "priority": 1,
        "tokens": 900,
        "action": "kept",
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"estimator": "provider"},
        {"m": 1.0},
        {"items": [{"item_id": "x", "priority": 0, "tokens": 1, "action": "truncated"}]},
    ],
)
def test_context_meta_refuses_invalid_values(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ContextMeta.model_validate(meta(**overrides))


@pytest.mark.parametrize(
    ("estimated", "actual", "ratio"),
    [
        (1200, 1000, 1.2),
        (900, 1000, 0.9),
        (1200, None, None),  # the provider reported no usage: unknown, never 0
        (1200, 0, None),  # no division by zero
        (None, 1000, None),
        (True, 1000, None),  # not a token count
    ],
)
def test_the_estimate_error_ratio_is_null_when_either_side_is_unknown(
    estimated: object, actual: int | None, ratio: float | None
) -> None:
    """D13 (REA-31): computed per attempt by the recorder."""
    assert estimate_error_ratio(estimated, actual) == ratio
