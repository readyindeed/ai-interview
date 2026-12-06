"""Canonical JSON and ``content_hash`` for revision dedup (M04 D7; REA-22)."""

import hashlib
import json
import math

import pytest

from app.canvas.schemas import canonical_json, content_hash, validate_canvas


def test_canonical_json_sorts_keys_without_whitespace_in_utf8() -> None:
    value = {"b": [1, {"z": "é", "a": None}], "a": True}
    assert canonical_json(value) == '{"a":true,"b":[1,{"a":null,"z":"é"}]}'.encode()


def test_the_same_content_in_another_key_order_gives_the_same_hash() -> None:
    graph_a = {
        "schema_version": 1,
        "nodes": [{"id": "n1", "label": "API", "type": "service"}],
        "edges": [],
    }
    graph_b = {
        "edges": [],
        "nodes": [{"type": "service", "label": "API", "id": "n1"}],
        "schema_version": 1,
    }
    layout_a = {"nodes": {"n1": {"x": 1.0, "y": 2.0}}, "edges": {}}
    layout_b = {"edges": {}, "nodes": {"n1": {"y": 2.0, "x": 1.0}}}
    assert content_hash(1, graph_a, layout_a) == content_hash(1, graph_b, layout_b)


def test_a_different_content_gives_a_different_hash() -> None:
    layout = {"nodes": {}, "edges": {}}
    one = {
        "schema_version": 1,
        "nodes": [{"id": "n1", "type": "service", "label": "A"}],
        "edges": [],
    }
    two = {
        "schema_version": 1,
        "nodes": [{"id": "n1", "type": "service", "label": "B"}],
        "edges": [],
    }
    assert content_hash(1, one, layout) != content_hash(1, two, layout)
    assert content_hash(1, one, layout) != content_hash(2, one, layout)


def test_the_hash_is_sha256_hex_of_the_documented_envelope() -> None:
    graph = {"schema_version": 1, "nodes": [], "edges": []}
    layout = {"nodes": {}, "edges": {}}
    envelope = {"schema_version": 1, "semantic_graph": graph, "layout": layout}
    expected = hashlib.sha256(
        json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    assert content_hash(1, graph, layout) == expected
    assert len(expected) == 64


def test_non_finite_numbers_cannot_be_hashed() -> None:
    with pytest.raises(ValueError):
        canonical_json({"x": math.nan})


def test_validated_models_in_another_order_hash_the_same() -> None:
    # Order normalisation makes the dedup in T03 independent of the client's order.
    nodes = [
        {"id": "n2", "type": "cache", "label": "Redis"},
        {"id": "n1", "type": "service", "label": "API"},
    ]
    edges = [{"id": "e1", "source": "n1", "target": "n2", "kind": "sync_request"}]
    layout = {"nodes": {"n2": {"x": 1, "y": 2}, "n1": {"x": 3, "y": 4}}, "edges": {}}
    g1, l1 = validate_canvas({"schema_version": 1, "nodes": nodes, "edges": edges}, layout)
    g2, l2 = validate_canvas(
        {"schema_version": 1, "nodes": list(reversed(nodes)), "edges": edges}, layout
    )
    assert content_hash(1, g1.model_dump(mode="json"), l1.model_dump(mode="json")) == content_hash(
        1, g2.model_dump(mode="json"), l2.model_dump(mode="json")
    )
