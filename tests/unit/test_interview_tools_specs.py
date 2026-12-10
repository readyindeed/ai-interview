"""Tool specs and their strict argument models (M05 D3, D5, D7, D8, D9, D12)."""

import json
from typing import Any

import pytest

from app.interview.domain.phases import Phase
from app.interview.tools.contracts import ToolCallError, ToolErrorCode, ToolName
from app.interview.tools.specs import (
    TOOL_SPECS,
    AddConstraintArguments,
    EstimateCapacityArguments,
    InspectCanvasArguments,
    duplicate_key,
    parse_arguments,
)
from app.llm.structured import strict_json_schema

CAPACITY = TOOL_SPECS[ToolName.ESTIMATE_CAPACITY]
CANVAS = TOOL_SPECS[ToolName.INSPECT_CANVAS]
CONSTRAINT = TOOL_SPECS[ToolName.ADD_CONSTRAINT]


def _capacity(**overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "daily_active_users": 1_000_000,
        "reads_per_user_per_day": 10.0,
        "writes_per_user_per_day": 1,
        "avg_read_response_bytes": 500,
        "avg_write_payload_bytes": 200,
        "retention_days": 365,
        "replication_factor": None,
        "peak_to_average_ratio": None,
    }
    return {**arguments, **overrides}


def _canvas(**overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "analyses": ["summary"],
        "from_node_id": None,
        "to_node_id": None,
        "node_id": None,
        "max_paths": None,
    }
    return {**arguments, **overrides}


def _parse_error(spec: Any, arguments: Any) -> ToolCallError:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    with pytest.raises(ToolCallError) as caught:
        parse_arguments(spec, raw)
    assert caught.value.code is ToolErrorCode.INVALID_ARGUMENTS
    return caught.value


# --- The specs -----------------------------------------------------------------------


def test_one_spec_per_tool_with_the_d3_phases_and_d12_timeouts() -> None:
    assert set(TOOL_SPECS) == set(ToolName)
    assert CAPACITY.allowed_phases == frozenset({Phase.CAPACITY_ESTIMATION, Phase.DEEP_DIVE})
    assert CANVAS.allowed_phases == frozenset({Phase.HIGH_LEVEL_DESIGN, Phase.DEEP_DIVE})
    assert CONSTRAINT.allowed_phases == frozenset({Phase.DEEP_DIVE})
    assert (CAPACITY.timeout_ms, CANVAS.timeout_ms, CONSTRAINT.timeout_ms) == (200, 500, 300)
    assert CAPACITY.arguments is EstimateCapacityArguments
    assert CANVAS.arguments is InspectCanvasArguments
    assert CONSTRAINT.arguments is AddConstraintArguments
    for name, spec in TOOL_SPECS.items():
        assert spec.name is name


# --- Strict-mode schemas ---------------------------------------------------------------


def _objects(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            found.append(node)
        for value in node.values():
            found.extend(_objects(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_objects(value))
    return found


@pytest.mark.parametrize("name", list(ToolName), ids=str)
def test_the_exported_schema_is_openai_strict(name: ToolName) -> None:
    spec = TOOL_SPECS[name]
    schema = spec.json_schema()
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text, "no references to resolve"
    assert "default" not in text, "a default would drop a field from required"
    assert "uniqueItems" not in text, "not in OpenAI's strict-mode keyword list"
    objects = _objects(schema)
    assert objects, "the arguments are an object"
    for node in objects:
        assert node["additionalProperties"] is False
        assert sorted(node["required"]) == sorted(node["properties"])
    # The app's own strictness check accepts it unchanged.
    assert strict_json_schema(spec.arguments) == schema


def test_the_capacity_schema_keeps_the_d7_bounds_and_nullability() -> None:
    properties = CAPACITY.json_schema()["properties"]
    users = properties["daily_active_users"]
    assert (users["type"], users["minimum"], users["maximum"]) == ("integer", 1, 10_000_000_000)
    nullable = {
        name for name, prop in properties.items() if {"type": "null"} in prop.get("anyOf", [])
    }
    assert nullable == set(properties) - {"daily_active_users"}
    reads = properties["reads_per_user_per_day"]["anyOf"][0]
    assert (reads["type"], reads["minimum"], reads["maximum"]) == ("number", 0, 1_000_000)


def test_the_canvas_schema_uses_the_m04_node_pattern() -> None:
    properties = CANVAS.json_schema()["properties"]
    for field in ("from_node_id", "to_node_id", "node_id"):
        assert properties[field]["anyOf"][0]["pattern"] == r"^n[1-9][0-9]{0,3}$"
    analyses = properties["analyses"]
    assert (analyses["minItems"], analyses["maxItems"]) == (1, 5)
    assert analyses["items"]["enum"] == [
        "summary",
        "disconnected_nodes",
        "cycles",
        "paths",
        "dependencies",
    ]


def test_the_constraint_schema_uses_the_d9_pattern() -> None:
    properties = CONSTRAINT.json_schema()["properties"]
    assert properties["constraint_id"]["pattern"] == r"^[a-z0-9_-]{1,64}$"


# --- estimate_capacity arguments (D7) -------------------------------------------------


def test_valid_capacity_arguments_parse() -> None:
    parsed = parse_arguments(CAPACITY, json.dumps(_capacity()))
    assert isinstance(parsed, EstimateCapacityArguments)
    assert parsed.writes_per_user_per_day == 1.0  # an integer is a valid number
    assert parsed.replication_factor is None


def test_capacity_bounds_are_inclusive() -> None:
    low = _capacity(
        daily_active_users=1,
        reads_per_user_per_day=0,
        writes_per_user_per_day=0,
        avg_read_response_bytes=0,
        avg_write_payload_bytes=0,
        retention_days=1,
        replication_factor=1,
        peak_to_average_ratio=1,
    )
    high = _capacity(
        daily_active_users=10_000_000_000,
        reads_per_user_per_day=1_000_000,
        writes_per_user_per_day=1_000_000,
        avg_read_response_bytes=1_000_000_000,
        avg_write_payload_bytes=1_000_000_000,
        retention_days=36_500,
        replication_factor=10,
        peak_to_average_ratio=20,
    )
    parse_arguments(CAPACITY, json.dumps(low))
    parse_arguments(CAPACITY, json.dumps(high))


def test_every_capacity_input_but_users_may_be_null() -> None:
    nulls = {key: None for key in _capacity() if key != "daily_active_users"}
    parse_arguments(CAPACITY, json.dumps(_capacity(**nulls)))
    _parse_error(CAPACITY, _capacity(daily_active_users=None))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("daily_active_users", 0),
        ("daily_active_users", 10_000_000_001),
        ("reads_per_user_per_day", -0.1),
        ("writes_per_user_per_day", 1_000_000.5),
        ("avg_read_response_bytes", -1),
        ("avg_write_payload_bytes", 1_000_000_001),
        ("retention_days", 0),
        ("retention_days", 36_501),
        ("replication_factor", 0),
        ("replication_factor", 11),
        ("peak_to_average_ratio", 0.99),
        ("peak_to_average_ratio", 20.01),
    ],
)
def test_capacity_values_out_of_range_are_invalid(field: str, value: float) -> None:
    _parse_error(CAPACITY, _capacity(**{field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("daily_active_users", "1000"),
        ("daily_active_users", 1000.0),
        ("daily_active_users", True),
        ("reads_per_user_per_day", "10"),
        ("reads_per_user_per_day", False),
        ("retention_days", [365]),
    ],
)
def test_capacity_values_of_the_wrong_type_are_invalid(field: str, value: Any) -> None:
    _parse_error(CAPACITY, _capacity(**{field: value}))


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_numbers_are_invalid(literal: str) -> None:
    raw = json.dumps(_capacity()).replace(
        '"reads_per_user_per_day": 10.0', f'"reads_per_user_per_day": {literal}'
    )
    assert literal in raw
    _parse_error(CAPACITY, raw)


def test_extra_and_missing_capacity_fields_are_invalid() -> None:
    _parse_error(CAPACITY, {**_capacity(), "currency": "usd"})
    missing = _capacity()
    del missing["retention_days"]
    _parse_error(CAPACITY, missing)


@pytest.mark.parametrize("raw", ["", "{", "[]", "null", '"text"', '{"daily_active_users": 1'])
def test_unparseable_or_non_object_arguments_are_invalid(raw: str) -> None:
    _parse_error(CAPACITY, raw)


def test_an_invalid_arguments_message_names_the_field_but_not_the_value() -> None:
    error = _parse_error(CAPACITY, _capacity(retention_days=99_999_999))
    assert "retention_days" in error.message
    assert "99999999" not in error.message
    assert len(error.message) <= 500


# --- inspect_canvas arguments (D8) ----------------------------------------------------


@pytest.mark.parametrize("node_id", ["n1", "n9", "n10", "n9999"])
def test_valid_node_ids(node_id: str) -> None:
    parse_arguments(CANVAS, json.dumps(_canvas(analyses=["dependencies"], node_id=node_id)))


# "n\u0661" ends in an Arabic-Indic digit, which ``\d`` would accept.
@pytest.mark.parametrize(
    "node_id", ["n0", "n01", "n10000", "e1", "N1", "n", "n1 ", "n\u0661", "n1\n"]
)
def test_invalid_node_ids(node_id: str) -> None:
    _parse_error(CANVAS, _canvas(analyses=["dependencies"], node_id=node_id))


def test_analyses_are_one_to_five_unique_known_values() -> None:
    every = ["summary", "disconnected_nodes", "cycles", "paths", "dependencies"]
    parse_arguments(
        CANVAS,
        json.dumps(_canvas(analyses=every, from_node_id="n1", to_node_id="n2", node_id="n3")),
    )
    _parse_error(CANVAS, _canvas(analyses=[]))
    _parse_error(CANVAS, _canvas(analyses=["summary", "summary"]))
    _parse_error(CANVAS, _canvas(analyses=["layout"]))
    _parse_error(CANVAS, _canvas(analyses="summary"))


@pytest.mark.parametrize("value", [0, 11, 2.0, "5"])
def test_max_paths_is_an_integer_from_one_to_ten(value: Any) -> None:
    _parse_error(CANVAS, _canvas(max_paths=value))


def test_max_paths_bounds_are_inclusive() -> None:
    parse_arguments(CANVAS, json.dumps(_canvas(max_paths=1)))
    parse_arguments(CANVAS, json.dumps(_canvas(max_paths=10)))


def test_paths_needs_both_ends_and_dependencies_needs_a_node() -> None:
    _parse_error(CANVAS, _canvas(analyses=["paths"], from_node_id="n1"))
    _parse_error(CANVAS, _canvas(analyses=["paths"], to_node_id="n2"))
    _parse_error(CANVAS, _canvas(analyses=["dependencies"]))
    parse_arguments(
        CANVAS, json.dumps(_canvas(analyses=["paths"], from_node_id="n1", to_node_id="n2"))
    )


def test_paths_from_a_node_to_itself_is_invalid() -> None:
    # Approved on 2026-12-09 (REA-56): a way back to the same node is a cycle.
    error = _parse_error(CANVAS, _canvas(analyses=["paths"], from_node_id="n3", to_node_id="n3"))
    assert "from_node_id and to_node_id must differ" in error.message
    # Without ``paths`` the two ends are not used, so they may be equal.
    parse_arguments(CANVAS, json.dumps(_canvas(from_node_id="n3", to_node_id="n3")))


def test_extra_canvas_fields_are_invalid() -> None:
    _parse_error(CANVAS, {**_canvas(), "revision_id": "r1"})


# --- add_constraint arguments (D9) -----------------------------------------------------


@pytest.mark.parametrize("constraint_id", ["a", "cache-outage", "eu_only_2", "x" * 64])
def test_valid_constraint_ids(constraint_id: str) -> None:
    parsed = parse_arguments(CONSTRAINT, json.dumps({"constraint_id": constraint_id}))
    assert isinstance(parsed, AddConstraintArguments)


@pytest.mark.parametrize("constraint_id", ["", "Cache", "a b", "x" * 65, "a.b", 7, None])
def test_invalid_constraint_ids(constraint_id: Any) -> None:
    _parse_error(CONSTRAINT, {"constraint_id": constraint_id})


def test_extra_constraint_fields_are_invalid() -> None:
    _parse_error(CONSTRAINT, {"constraint_id": "a", "force": True})


# --- Duplicate key (D5) ----------------------------------------------------------------


def test_the_duplicate_key_is_the_name_and_canonical_parsed_arguments() -> None:
    first = parse_arguments(CAPACITY, json.dumps(_capacity()))
    reordered = dict(reversed(list(_capacity(writes_per_user_per_day=1.0).items())))
    second = parse_arguments(CAPACITY, json.dumps(reordered))
    assert duplicate_key(CAPACITY.name, first) == duplicate_key(CAPACITY.name, second)
    other = parse_arguments(CAPACITY, json.dumps(_capacity(retention_days=30)))
    assert duplicate_key(CAPACITY.name, first) != duplicate_key(CAPACITY.name, other)


def test_the_duplicate_key_separates_tools() -> None:
    arguments = parse_arguments(CONSTRAINT, json.dumps({"constraint_id": "a"}))
    key = duplicate_key(ToolName.ADD_CONSTRAINT, arguments)
    assert key.startswith("add_constraint:")
    assert json.loads(key.removeprefix("add_constraint:")) == {"constraint_id": "a"}
