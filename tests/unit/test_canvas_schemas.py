"""Graph and layout validation (M04 D3-D6; REA-22).

Every rule has a passing and a failing case. Failures are checked through the
stable ``{path, code}`` details that ``validate_canvas`` raises, which is the
contract the canvas API returns as ``error.details`` (D8).
"""

import json
import unicodedata
from typing import Any

import pytest

from app.canvas.schemas import (
    EDGE_KINDS,
    MAX_EDGES,
    MAX_NODES,
    NODE_TYPES,
    CanvasErrorDetail,
    CanvasLayoutV1,
    CanvasValidationError,
    SemanticGraphV1,
    validate_canvas,
)


def node(node_id: str = "n1", **fields: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "service", "label": "API", **fields}


def edge(
    edge_id: str = "e1", source: str = "n1", target: str = "n2", **fields: Any
) -> dict[str, Any]:
    return {"id": edge_id, "source": source, "target": target, "kind": "sync_request", **fields}


def graph(
    nodes: list[dict[str, Any]] | None = None, edges: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "nodes": [node("n1"), node("n2")] if nodes is None else nodes,
        "edges": [] if edges is None else edges,
    }


def layout(
    nodes: dict[str, Any] | None = None, edges: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {"nodes": nodes or {}, "edges": edges or {}}


def errors(semantic_graph: Any, canvas_layout: Any = None) -> list[CanvasErrorDetail]:
    with pytest.raises(CanvasValidationError) as caught:
        validate_canvas(semantic_graph, layout() if canvas_layout is None else canvas_layout)
    return list(caught.value.details)


def detail(path: str, code: str) -> CanvasErrorDetail:
    return CanvasErrorDetail(path=path, code=code)


# -- the whole document ----------------------------------------------------------


def test_a_valid_canvas_returns_both_models() -> None:
    g, lay = validate_canvas(
        graph(
            nodes=[
                node("n1", type="client", label="Browser"),
                node(
                    "n2",
                    type="database",
                    label="Users DB",
                    description="Primary store.\nReplicated.",
                    attributes={"engine": "postgres", "replicas": "3"},
                ),
            ],
            edges=[edge("e1", "n1", "n2", kind="data_flow", label="reads")],
        ),
        layout(
            nodes={"n1": {"x": 0, "y": -10.5}, "n2": {"x": 1e6, "y": -1e6, "w": 120, "h": 1e4}},
            edges={"e1": {"source_handle": "right", "target_handle": "left-1"}},
        ),
    )
    assert isinstance(g, SemanticGraphV1)
    assert isinstance(lay, CanvasLayoutV1)
    assert g.nodes[1].attributes == {"engine": "postgres", "replicas": "3"}
    assert lay.nodes["n1"].x == 0.0


def test_the_empty_canvas_is_valid() -> None:
    g, lay = validate_canvas(graph(nodes=[], edges=[]), layout())
    assert g.nodes == () and g.edges == ()
    assert lay.nodes == {} and lay.edges == {}


def test_both_models_are_frozen() -> None:
    g, _ = validate_canvas(graph(), layout())
    with pytest.raises(ValueError):
        g.nodes[0].label = "changed"  # type: ignore[misc]


# -- schema_version and unknown fields (D5) ----------------------------------------


@pytest.mark.parametrize("version", [2, 0, "1", True, 1.0, None])
def test_only_schema_version_1_is_accepted(version: Any) -> None:
    assert errors({**graph(), "schema_version": version}) == [
        detail("semantic_graph.schema_version", "unsupported_schema_version")
    ]


def test_schema_version_is_required() -> None:
    body = graph()
    del body["schema_version"]
    assert errors(body) == [detail("semantic_graph.schema_version", "missing_field")]


@pytest.mark.parametrize(
    ("body_path", "expected_path"),
    [
        ("graph", "semantic_graph.extra"),
        ("node", "semantic_graph.nodes[0].extra"),
        ("edge", "semantic_graph.edges[0].extra"),
        ("layout", "layout.extra"),
        ("layout_node", "layout.nodes.n1.extra"),
        ("layout_edge", "layout.edges.e1.extra"),
    ],
)
def test_unknown_fields_are_rejected(body_path: str, expected_path: str) -> None:
    g = graph(edges=[edge()])
    lay = layout(nodes={"n1": {"x": 0, "y": 0}}, edges={"e1": {}})
    target = {
        "graph": g,
        "node": g["nodes"][0],
        "edge": g["edges"][0],
        "layout": lay,
        "layout_node": lay["nodes"]["n1"],
        "layout_edge": lay["edges"]["e1"],
    }[body_path]
    target["extra"] = 1
    assert errors(g, lay) == [detail(expected_path, "unknown_field")]


def test_a_missing_required_field_is_reported() -> None:
    bad = node("n1")
    del bad["label"]
    assert errors(graph(nodes=[bad])) == [detail("semantic_graph.nodes[0].label", "missing_field")]


@pytest.mark.parametrize("value", ["not a graph", [], None, 3])
def test_a_non_object_graph_is_an_invalid_type(value: Any) -> None:
    assert errors(value) == [detail("semantic_graph", "invalid_type")]


def test_wrong_value_types_are_rejected_without_coercion() -> None:
    assert errors(graph(nodes=[node("n1", label=5)])) == [
        detail("semantic_graph.nodes[0].label", "invalid_type")
    ]


# -- IDs (D3) ---------------------------------------------------------------------


@pytest.mark.parametrize("node_id", ["n1", "n9", "n10", "n9999"])
def test_valid_node_ids(node_id: str) -> None:
    g, _ = validate_canvas(graph(nodes=[node(node_id)]), layout())
    assert g.nodes[0].id == node_id


@pytest.mark.parametrize(
    "node_id", ["n0", "n01", "n10000", "N1", "e1", "n", "1", "n1\n", " n1", "n\uff11", "n\u0663"]
)
def test_bad_node_ids_are_rejected(node_id: str) -> None:
    assert errors(graph(nodes=[node(node_id)])) == [
        detail("semantic_graph.nodes[0].id", "invalid_id")
    ]


@pytest.mark.parametrize("edge_id", ["e0", "e01", "e10000", "n1", "E1"])
def test_bad_edge_ids_are_rejected(edge_id: str) -> None:
    assert errors(graph(edges=[edge(edge_id)])) == [
        detail("semantic_graph.edges[0].id", "invalid_id")
    ]


def test_a_bad_edge_reference_pattern_is_an_invalid_id() -> None:
    assert errors(graph(edges=[edge(source="x1")])) == [
        detail("semantic_graph.edges[0].source", "invalid_id")
    ]


def test_duplicate_node_ids_are_rejected() -> None:
    assert errors(graph(nodes=[node("n1"), node("n2"), node("n1")])) == [
        detail("semantic_graph.nodes[2].id", "duplicate_id")
    ]


def test_duplicate_edge_ids_are_rejected() -> None:
    edges = [edge("e1", "n1", "n2"), edge("e1", "n2", "n1")]
    assert errors(graph(edges=edges)) == [detail("semantic_graph.edges[1].id", "duplicate_id")]


# -- node types and edge kinds (D4) -------------------------------------------------


def test_node_types_and_edge_kinds_are_exactly_the_d4_lists() -> None:
    assert NODE_TYPES == (
        "client",
        "cdn",
        "load_balancer",
        "api_gateway",
        "service",
        "worker",
        "cache",
        "database",
        "object_storage",
        "message_queue",
        "search_index",
        "external_service",
        "other",
    )
    assert EDGE_KINDS == ("sync_request", "async_message", "data_flow", "replication")


@pytest.mark.parametrize("node_type", NODE_TYPES)
def test_every_node_type_is_accepted(node_type: str) -> None:
    validate_canvas(graph(nodes=[node(type=node_type)]), layout())


@pytest.mark.parametrize("edge_kind", EDGE_KINDS)
def test_every_edge_kind_is_accepted(edge_kind: str) -> None:
    validate_canvas(graph(edges=[edge(kind=edge_kind)]), layout())


@pytest.mark.parametrize("node_type", ["queue", "Service", "", "server"])
def test_an_unknown_node_type_is_rejected(node_type: str) -> None:
    assert errors(graph(nodes=[node(type=node_type)])) == [
        detail("semantic_graph.nodes[0].type", "invalid_node_type")
    ]


def test_an_unknown_edge_kind_is_rejected() -> None:
    assert errors(graph(edges=[edge(kind="http")])) == [
        detail("semantic_graph.edges[0].kind", "invalid_edge_kind")
    ]


# -- edge rules (D5) ------------------------------------------------------------------


def test_edges_are_directed_so_opposite_edges_are_not_duplicates() -> None:
    g, _ = validate_canvas(graph(edges=[edge("e1", "n1", "n2"), edge("e2", "n2", "n1")]), layout())
    assert [(e.source, e.target) for e in g.edges] == [("n1", "n2"), ("n2", "n1")]


def test_the_same_pair_with_another_kind_is_not_a_duplicate() -> None:
    validate_canvas(
        graph(edges=[edge("e1"), edge("e2", kind="async_message")]),
        layout(),
    )


def test_a_duplicate_source_target_kind_is_rejected() -> None:
    assert errors(graph(edges=[edge("e1"), edge("e2", label="again")])) == [
        detail("semantic_graph.edges[1]", "duplicate_edge")
    ]


def test_a_self_loop_is_rejected() -> None:
    assert errors(graph(edges=[edge(source="n1", target="n1")])) == [
        detail("semantic_graph.edges[0]", "self_loop")
    ]


def test_unknown_edge_references_are_rejected() -> None:
    assert errors(graph(edges=[edge("e1", "n7", "n2"), edge("e2", "n1", "n8")])) == [
        detail("semantic_graph.edges[0].source", "unknown_node_ref"),
        detail("semantic_graph.edges[1].target", "unknown_node_ref"),
    ]


# -- limits (D5) -------------------------------------------------------------------------


def _many_nodes(count: int) -> list[dict[str, Any]]:
    return [node(f"n{i}") for i in range(1, count + 1)]


def _many_edges(count: int) -> list[dict[str, Any]]:
    # 200 distinct (source, target) pairs over 15 nodes, all with one kind.
    pairs = [(s, t) for s in range(1, 16) for t in range(1, 16) if s != t]
    return [edge(f"e{i}", f"n{s}", f"n{t}") for i, (s, t) in enumerate(pairs[:count], start=1)]


def test_the_node_and_edge_limits_are_100_and_200() -> None:
    assert (MAX_NODES, MAX_EDGES) == (100, 200)
    g, _ = validate_canvas(graph(nodes=_many_nodes(100)), layout())
    assert len(g.nodes) == 100
    g, _ = validate_canvas(graph(nodes=_many_nodes(15), edges=_many_edges(200)), layout())
    assert len(g.edges) == 200


def test_101_nodes_are_rejected() -> None:
    assert errors(graph(nodes=_many_nodes(101))) == [
        detail("semantic_graph.nodes", "too_many_nodes")
    ]


def test_201_edges_are_rejected() -> None:
    edges = [*_many_edges(200), edge("e201", "n1", "n2", kind="replication")]
    assert errors(graph(nodes=_many_nodes(15), edges=edges)) == [
        detail("semantic_graph.edges", "too_many_edges")
    ]


# -- text fields (D5) --------------------------------------------------------------------


@pytest.mark.parametrize(("length", "ok"), [(1, True), (60, True), (0, False), (61, False)])
def test_node_label_length(length: int, ok: bool) -> None:
    body = graph(nodes=[node(label="x" * length)])
    if ok:
        validate_canvas(body, layout())
    else:
        code = "too_short" if length == 0 else "too_long"
        assert errors(body) == [detail("semantic_graph.nodes[0].label", code)]


@pytest.mark.parametrize(("length", "ok"), [(1, True), (60, True), (0, False), (61, False)])
def test_edge_label_length(length: int, ok: bool) -> None:
    body = graph(edges=[edge(label="x" * length)])
    if ok:
        validate_canvas(body, layout())
    else:
        code = "too_short" if length == 0 else "too_long"
        assert errors(body) == [detail("semantic_graph.edges[0].label", code)]


def test_optional_text_may_be_omitted_or_null() -> None:
    g, _ = validate_canvas(
        graph(nodes=[node("n1", description=None), node("n2")], edges=[edge(label=None)]),
        layout(),
    )
    assert g.nodes[0].description is None and g.edges[0].label is None
    assert g.nodes[1].attributes == {}


@pytest.mark.parametrize(("length", "ok"), [(1, True), (280, True), (0, False), (281, False)])
def test_description_length(length: int, ok: bool) -> None:
    body = graph(nodes=[node(description="x" * length)])
    if ok:
        validate_canvas(body, layout())
    else:
        code = "too_short" if length == 0 else "too_long"
        assert errors(body) == [detail("semantic_graph.nodes[0].description", code)]


def test_nfc_normalises_a_decomposed_label() -> None:
    decomposed = "Cafe\u0301"  # "e" + combining acute accent
    assert not unicodedata.is_normalized("NFC", decomposed)
    g, _ = validate_canvas(
        graph(
            nodes=[node(label=decomposed, description=decomposed, attributes={"k": decomposed})],
            edges=[],
        ),
        layout(),
    )
    assert g.nodes[0].label == "Café"
    assert g.nodes[0].description == "Café"
    assert g.nodes[0].attributes == {"k": "Café"}


def test_edge_labels_are_normalised_too() -> None:
    g, _ = validate_canvas(graph(edges=[edge(label="Cafe\u0301")]), layout())
    assert g.edges[0].label == "Café"


def test_the_length_limit_applies_after_normalisation() -> None:
    # 60 composed characters are 120 code points when decomposed.
    g, _ = validate_canvas(graph(nodes=[node(label="e\u0301" * 60)]), layout())
    assert g.nodes[0].label == "é" * 60


@pytest.mark.parametrize("char", ["\x00", "\x07", "\t", "\x1b", "\x7f", "\x85", "\x9f"])
def test_a_control_character_in_a_label_is_rejected(char: str) -> None:
    assert errors(graph(nodes=[node(label=f"API{char}gw")])) == [
        detail("semantic_graph.nodes[0].label", "control_character")
    ]


@pytest.mark.parametrize("char", ["\n", "\r", "\u2028", "\u2029"])
def test_a_newline_in_a_label_is_rejected(char: str) -> None:
    assert errors(graph(nodes=[node(label=f"two{char}lines")])) == [
        detail("semantic_graph.nodes[0].label", "newline_not_allowed")
    ]


@pytest.mark.parametrize(
    ("value", "path_suffix"),
    [
        ({"label": "a\nb"}, "label"),
        ({"attributes": {"k": "a\nb"}}, "attributes.k"),
    ],
)
def test_other_single_line_fields_reject_newlines(value: dict[str, Any], path_suffix: str) -> None:
    body = graph(edges=[edge(**value)]) if "label" in value else graph(nodes=[node(**value)])
    prefix = "semantic_graph.edges[0]" if "label" in value else "semantic_graph.nodes[0]"
    assert errors(body) == [detail(f"{prefix}.{path_suffix}", "newline_not_allowed")]


def test_a_description_may_contain_newlines() -> None:
    g, _ = validate_canvas(graph(nodes=[node(description="line one\nline two\n")]), layout())
    assert g.nodes[0].description == "line one\nline two\n"


@pytest.mark.parametrize("char", ["\r", "\u2028", "\u2029"])
def test_a_description_allows_only_lf_as_a_line_break(char: str) -> None:
    assert errors(graph(nodes=[node(description=f"a{char}b")])) == [
        detail("semantic_graph.nodes[0].description", "newline_not_allowed")
    ]


def test_a_control_character_in_a_description_is_rejected() -> None:
    assert errors(graph(nodes=[node(description="a\x00b")])) == [
        detail("semantic_graph.nodes[0].description", "control_character")
    ]


LONE_SURROGATES = [chr(0xD800), chr(0xDBFF), chr(0xDC00), chr(0xDFFF)]


@pytest.mark.parametrize("char", LONE_SURROGATES)
@pytest.mark.parametrize(
    ("make", "path"),
    [
        (lambda t: graph(nodes=[node(label=t)]), "semantic_graph.nodes[0].label"),
        (lambda t: graph(nodes=[node(description=t)]), "semantic_graph.nodes[0].description"),
        (
            lambda t: graph(nodes=[node(attributes={"k": t})]),
            "semantic_graph.nodes[0].attributes.k",
        ),
        (lambda t: graph(edges=[edge(label=t)]), "semantic_graph.edges[0].label"),
    ],
    ids=["label", "description", "attribute", "edge_label"],
)
def test_a_lone_surrogate_is_rejected(char: str, make: Any, path: str) -> None:
    # A JSON "\ud800" escape parses to a lone surrogate, which UTF-8 (canonical
    # JSON, PostgreSQL) cannot encode. Approved on REA-22, 2026-12-06.
    assert errors(make(f"a{char}b")) == [detail(path, "invalid_character")]


def test_a_surrogate_pair_from_json_is_a_valid_character() -> None:
    # json.loads joins an escaped pair into one astral character.
    label = json.loads('"\\ud83d\\ude00"')
    g, _ = validate_canvas(graph(nodes=[node(label=label)]), layout())
    assert g.nodes[0].label == "\U0001f600"


def test_format_characters_are_allowed() -> None:
    # Emoji with a zero-width joiner: Unicode category Cf, not Cc.
    label = "Team \U0001f468\u200d\U0001f4bb"
    g, _ = validate_canvas(graph(nodes=[node(label=label)]), layout())
    assert g.nodes[0].label == label


# -- attributes (D5) ---------------------------------------------------------------------


def test_eight_attributes_are_allowed_and_nine_are_not() -> None:
    eight = {f"k{i}": "v" for i in range(8)}
    validate_canvas(graph(nodes=[node(attributes=eight)]), layout())
    nine = {f"k{i}": "v" for i in range(9)}
    assert errors(graph(nodes=[node(attributes=nine)])) == [
        detail("semantic_graph.nodes[0].attributes", "too_many_attributes")
    ]


@pytest.mark.parametrize("key", ["a", "engine", "read_qps", "k" + "x" * 31])
def test_valid_attribute_keys(key: str) -> None:
    validate_canvas(graph(nodes=[node(attributes={key: "v"})]), layout())


@pytest.mark.parametrize("key", ["", "Engine", "1st", "_x", "read-qps", "k" + "x" * 32, "kö"])
def test_bad_attribute_keys_are_rejected(key: str) -> None:
    assert errors(graph(nodes=[node(attributes={key: "v"})])) == [
        detail("semantic_graph.nodes[0].attributes.*", "invalid_attribute_key")
    ]


@pytest.mark.parametrize(("length", "ok"), [(1, True), (100, True), (0, False), (101, False)])
def test_attribute_value_length(length: int, ok: bool) -> None:
    body = graph(nodes=[node(attributes={"engine": "x" * length})])
    if ok:
        validate_canvas(body, layout())
    else:
        code = "too_short" if length == 0 else "too_long"
        assert errors(body) == [detail("semantic_graph.nodes[0].attributes.engine", code)]


@pytest.mark.parametrize("key", ["nodes", "edges", "attributes"])
def test_an_attribute_named_like_a_collection_reports_its_own_length(key: str) -> None:
    assert errors(graph(nodes=[node(attributes={key: "x" * 101})])) == [
        detail(f"semantic_graph.nodes[0].attributes.{key}", "too_long")
    ]


@pytest.mark.parametrize("value", [3, True, None, ["a"]])
def test_attribute_values_are_strings_only(value: Any) -> None:
    assert errors(graph(nodes=[node(attributes={"replicas": value})])) == [
        detail("semantic_graph.nodes[0].attributes.replicas", "invalid_type")
    ]


# -- order normalisation (approved 2026-12-06) -------------------------------------------


def test_nodes_and_edges_are_sorted_by_numeric_id() -> None:
    g, _ = validate_canvas(
        graph(
            nodes=[node("n10"), node("n2"), node("n1")],
            edges=[edge("e10", "n1", "n2"), edge("e2", "n2", "n10"), edge("e1", "n10", "n1")],
        ),
        layout(),
    )
    assert [n.id for n in g.nodes] == ["n1", "n2", "n10"]
    assert [e.id for e in g.edges] == ["e1", "e2", "e10"]


def test_model_validate_applies_the_same_rules() -> None:
    # Reading JSONB back (T03) may use the model directly.
    g = SemanticGraphV1.model_validate(graph(nodes=[node("n2"), node("n1")]))
    assert [n.id for n in g.nodes] == ["n1", "n2"]
    with pytest.raises(CanvasValidationError) as caught:
        SemanticGraphV1.model_validate(graph(edges=[edge(source="n1", target="n1")]))
    assert caught.value.details == (detail("edges[0]", "self_loop"),)


# -- layout (D6) ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [1e6, -1e6, 0, 3, -2.5])
def test_coordinates_within_range_are_accepted(value: float) -> None:
    validate_canvas(graph(), layout(nodes={"n1": {"x": value, "y": value}}))


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("value", [1e6 + 1, -1e6 - 1, 1e300])
def test_coordinates_over_1e6_are_rejected(axis: str, value: float) -> None:
    position = {"x": 0, "y": 0, axis: value}
    assert errors(graph(), layout(nodes={"n1": position})) == [
        detail(f"layout.nodes.n1.{axis}", "out_of_range")
    ]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("field", ["x", "y", "w", "h"])
def test_non_finite_numbers_are_rejected(field: str, value: float) -> None:
    position = {"x": 0, "y": 0, field: value}
    assert errors(graph(), layout(nodes={"n1": position})) == [
        detail(f"layout.nodes.n1.{field}", "non_finite_number")
    ]


@pytest.mark.parametrize("field", ["w", "h"])
@pytest.mark.parametrize(
    ("value", "ok"), [(0.5, True), (1e4, True), (0, False), (-1, False), (1e4 + 1, False)]
)
def test_sizes_are_positive_and_at_most_1e4(field: str, value: float, ok: bool) -> None:
    lay = layout(nodes={"n1": {"x": 0, "y": 0, field: value}})
    if ok:
        validate_canvas(graph(), lay)
    else:
        assert errors(graph(), lay) == [detail(f"layout.nodes.n1.{field}", "out_of_range")]


@pytest.mark.parametrize("value", ["1", True, None])
def test_coordinates_must_be_numbers(value: Any) -> None:
    assert errors(graph(), layout(nodes={"n1": {"x": value, "y": 0}})) == [
        detail("layout.nodes.n1.x", "invalid_type")
    ]


def test_a_position_needs_x_and_y() -> None:
    assert errors(graph(), layout(nodes={"n1": {"x": 0}})) == [
        detail("layout.nodes.n1.y", "missing_field")
    ]


def test_missing_layout_entries_are_allowed() -> None:
    _, lay = validate_canvas(graph(edges=[edge()]), layout(nodes={"n2": {"x": 1, "y": 2}}))
    assert set(lay.nodes) == {"n2"} and lay.edges == {}


def test_layout_keys_must_exist_in_the_semantic_graph() -> None:
    lay = layout(nodes={"n1": {"x": 0, "y": 0}, "n7": {"x": 0, "y": 0}}, edges={"e3": {}})
    assert errors(graph(edges=[edge()]), lay) == [
        detail("layout.nodes.n7", "unknown_layout_key"),
        detail("layout.edges.e3", "unknown_layout_key"),
    ]


def test_a_node_id_is_not_an_edge_layout_key() -> None:
    assert errors(graph(edges=[edge()]), layout(edges={"n1": {}})) == [
        detail("layout.edges.n1", "invalid_id")
    ]


def test_a_bad_layout_key_is_an_invalid_id_without_echoing_the_key() -> None:
    assert errors(graph(), layout(nodes={"Secret Key": {"x": 0, "y": 0}})) == [
        detail("layout.nodes.*", "invalid_id")
    ]


@pytest.mark.parametrize("handle", ["top", "right-1", "A_b", "x" * 32])
def test_valid_handles(handle: str) -> None:
    validate_canvas(
        graph(edges=[edge()]),
        layout(edges={"e1": {"source_handle": handle, "target_handle": handle}}),
    )


@pytest.mark.parametrize("handle", ["", "x" * 33, "has space", "a.b", "ö"])
def test_bad_handles_are_rejected(handle: str) -> None:
    assert errors(graph(edges=[edge()]), layout(edges={"e1": {"target_handle": handle}})) == [
        detail("layout.edges.e1.target_handle", "invalid_value")
    ]


def test_the_layout_must_have_both_maps() -> None:
    assert errors(graph(), {"nodes": {}}) == [detail("layout.edges", "missing_field")]


def test_graph_and_layout_errors_are_reported_together() -> None:
    assert errors(
        graph(nodes=[node(label="")]), layout(nodes={"n1": {"x": float("nan"), "y": 0}})
    ) == [
        detail("semantic_graph.nodes[0].label", "too_short"),
        detail("layout.nodes.n1.x", "non_finite_number"),
    ]
