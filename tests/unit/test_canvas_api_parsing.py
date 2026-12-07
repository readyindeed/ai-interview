"""The canvas PUT's own parsing: ``If-Match`` and the request body (M04 D8; REA-41).

The routes themselves run against PostgreSQL in ``tests/integration/test_canvas_api.py``.
"""

import json
from typing import Any

import pytest

from app.canvas import api as canvas_api
from app.canvas.api import expected_version, parse_canvas_body
from app.canvas.schemas import CanvasValidationError

SENTINEL = "SENTINEL-label-4c1d"

GRAPH: dict[str, Any] = {
    "schema_version": 1,
    "nodes": [{"id": "n1", "type": "service", "label": "API"}],
    "edges": [],
}
LAYOUT: dict[str, Any] = {"nodes": {"n1": {"x": 0, "y": 0}}, "edges": {}}


def body(**overrides: object) -> bytes:
    value: dict[str, object] = {"schema_version": 1, "semantic_graph": GRAPH, "layout": LAYOUT}
    value.update(overrides)
    return json.dumps(value).encode()


def details_of(raw: bytes) -> list[tuple[str, str]]:
    with pytest.raises(CanvasValidationError) as caught:
        parse_canvas_body(raw)
    return [(d.path, d.code) for d in caught.value.details]


# --- If-Match ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "version"), [('"0"', 0), ('"1"', 1), ('"123456"', 123456)])
def test_a_strong_etag_names_a_version(value: str, version: int) -> None:
    assert expected_version(value) == version


@pytest.mark.parametrize(
    "value",
    [
        "*",
        'W/"1"',
        "1",
        '"01"',
        '"-1"',
        '"1.0"',
        '""',
        '"1", "2"',
        ' "1"',
        '"1" ',
        '"' + chr(0x0661) + '"',  # an Arabic-Indic one: not an ASCII digit
        "",
    ],
)
def test_anything_else_matches_no_version(value: str) -> None:
    assert expected_version(value) is None


# --- body -------------------------------------------------------------------------------------


def test_a_valid_body_gives_the_validated_models() -> None:
    graph, layout = parse_canvas_body(body())
    assert [n.label for n in graph.nodes] == ["API"]
    assert set(layout.nodes) == {"n1"}


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{",
        b"not json",
        b"\xff\xfe{}",
        b'\xef\xbb\xbf{"a": 1}',  # a UTF-8 BOM
        b'{"schema_version": NaN}',
        b'{"schema_version": Infinity}',
    ],
)
def test_malformed_json_is_invalid_json(raw: bytes) -> None:
    assert details_of(raw) == [("", "invalid_json")]


def test_a_parser_recursion_error_is_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Too deep for the parser: ``RecursionError`` is a client error, never a 500."""

    def too_deep(*args: object, **kwargs: object) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(canvas_api.json, "loads", too_deep)
    assert details_of(b"[[[]]]") == [("", "invalid_json")]


def test_deeply_nested_json_is_rejected_on_every_platform() -> None:
    """Where the parser's depth limit lies depends on the platform: CPython 3.14
    bounds recursion by the C stack. Too deep is ``invalid_json`` (Windows, in our
    runs); parsed, the array is not an object, so ``invalid_type`` (Linux CI).
    Either way it is a 422 detail, never an exception that escapes."""
    raw = b"[" * 100_000 + b"]" * 100_000
    assert details_of(raw) in ([("", "invalid_json")], [("", "invalid_type")])


@pytest.mark.parametrize("raw", [b"[]", b"1", b'"x"', b"null"])
def test_a_body_that_is_not_an_object_is_invalid_type(raw: bytes) -> None:
    assert details_of(raw) == [("", "invalid_type")]


def test_missing_top_level_fields_are_reported() -> None:
    assert details_of(b"{}") == [
        ("schema_version", "missing_field"),
        ("semantic_graph", "missing_field"),
        ("layout", "missing_field"),
    ]


def test_an_unknown_top_level_field_never_echoes_its_name() -> None:
    assert details_of(body(**{SENTINEL: 1})) == [("*", "unknown_field")]


@pytest.mark.parametrize("value", [2, "1", True, 1.0, None])
def test_the_top_level_schema_version_must_be_the_integer_1(value: object) -> None:
    assert details_of(body(schema_version=value)) == [
        ("schema_version", "unsupported_schema_version")
    ]


def test_graph_and_layout_errors_carry_the_t01_paths() -> None:
    graph = {**GRAPH, "edges": [{"id": "e1", "source": "n1", "target": "n9", "kind": "data_flow"}]}
    assert details_of(body(semantic_graph=graph)) == [
        ("semantic_graph.edges[0].target", "unknown_node_ref")
    ]


def test_top_level_and_nested_errors_are_reported_together() -> None:
    raw = json.dumps({"schema_version": 3, "semantic_graph": GRAPH, "layout": []}).encode()
    assert details_of(raw) == [
        ("schema_version", "unsupported_schema_version"),
        ("layout", "invalid_type"),
    ]


def test_no_detail_or_message_contains_candidate_text() -> None:
    graph = {
        "schema_version": 1,
        "nodes": [{"id": "n1", "type": "service", "label": SENTINEL + "\n"}],
        "edges": [],
    }
    with pytest.raises(CanvasValidationError) as caught:
        parse_canvas_body(body(semantic_graph=graph, **{SENTINEL: SENTINEL}))
    assert SENTINEL not in repr(caught.value.details)
    assert SENTINEL not in str(caught.value)
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None
