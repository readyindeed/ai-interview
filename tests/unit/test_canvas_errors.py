"""Canvas validation errors never echo candidate text (M04 D8, D14; REA-22).

Pydantic's own messages and ``input_value`` fields repeat the submitted value.
``CanvasValidationError`` carries only ``{path, code}`` pairs and is raised
without the Pydantic error attached, so neither the API body nor a logged
traceback can contain a label or description.
"""

import logging
import traceback
from typing import Any

import pytest

from app.canvas.schemas import CanvasErrorDetail, CanvasValidationError, validate_canvas

SENTINEL = "SENTINEL-7f3a"


def _raise(semantic_graph: Any, layout: Any) -> CanvasValidationError:
    with pytest.raises(CanvasValidationError) as caught:
        validate_canvas(semantic_graph, layout)
    return caught.value


def _everything_about(exc: CanvasValidationError) -> str:
    parts = [str(exc), repr(exc), repr(exc.details), repr(exc.args)]
    parts.append("".join(traceback.format_exception(exc)))
    parts.extend(d.model_dump_json() for d in exc.details)
    return "\n".join(parts)


FIELD_FAILURES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    # Each case puts the sentinel in candidate text and makes that text invalid.
    "label too long": (
        {"nodes": [{"id": "n1", "type": "service", "label": SENTINEL * 10}], "edges": []},
        {"nodes": {}, "edges": {}},
    ),
    "label with newline": (
        {"nodes": [{"id": "n1", "type": "service", "label": f"{SENTINEL}\nx"}], "edges": []},
        {"nodes": {}, "edges": {}},
    ),
    "label with control character": (
        {"nodes": [{"id": "n1", "type": "service", "label": f"{SENTINEL}\x00"}], "edges": []},
        {"nodes": {}, "edges": {}},
    ),
    "description too long": (
        {
            "nodes": [{"id": "n1", "type": "service", "label": "ok", "description": SENTINEL * 30}],
            "edges": [],
        },
        {"nodes": {}, "edges": {}},
    ),
    "label as node type": (
        {"nodes": [{"id": "n1", "type": SENTINEL, "label": "ok"}], "edges": []},
        {"nodes": {}, "edges": {}},
    ),
    "label as id": (
        {"nodes": [{"id": SENTINEL, "type": "service", "label": "ok"}], "edges": []},
        {"nodes": {}, "edges": {}},
    ),
    "label as attribute key": (
        {
            "nodes": [
                {"id": "n1", "type": "service", "label": "ok", "attributes": {SENTINEL: "v"}}
            ],
            "edges": [],
        },
        {"nodes": {}, "edges": {}},
    ),
    "label as unknown field name": (
        {"nodes": [{"id": "n1", "type": "service", "label": "ok", SENTINEL: 1}], "edges": []},
        {"nodes": {}, "edges": {}},
    ),
    "label as layout key": (
        {"nodes": [], "edges": []},
        {"nodes": {SENTINEL: {"x": 0, "y": 0}}, "edges": {}},
    ),
    "label as handle": (
        {"nodes": [], "edges": []},
        {"nodes": {}, "edges": {"e1": {"source_handle": SENTINEL + " x"}}},
    ),
    "label as coordinate": (
        {"nodes": [], "edges": []},
        {"nodes": {"n1": {"x": SENTINEL, "y": 0}}, "edges": {}},
    ),
}


@pytest.mark.parametrize("case", FIELD_FAILURES, ids=str)
def test_error_details_never_contain_candidate_text(case: str) -> None:
    semantic_graph, layout = FIELD_FAILURES[case]
    exc = _raise({"schema_version": 1, **semantic_graph}, layout)
    assert exc.details, "the case must fail"
    assert SENTINEL not in _everything_about(exc)
    assert SENTINEL.lower() not in _everything_about(exc).lower()


def test_graph_rule_errors_never_contain_labels() -> None:
    exc = _raise(
        {
            "schema_version": 1,
            "nodes": [{"id": "n1", "type": "service", "label": SENTINEL}],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n1", "kind": "data_flow", "label": SENTINEL}
            ],
        },
        {"nodes": {}, "edges": {}},
    )
    assert exc.details == (CanvasErrorDetail(path="semantic_graph.edges[0]", code="self_loop"),)
    assert SENTINEL not in _everything_about(exc)


def test_the_pydantic_error_is_not_attached() -> None:
    exc = _raise(
        {"schema_version": 1, "nodes": [{"id": "n1", "type": "x", "label": SENTINEL}], "edges": []},
        {"nodes": {}, "edges": {}},
    )
    assert exc.__cause__ is None
    assert exc.__context__ is None


def test_a_logged_exception_does_not_contain_candidate_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("test.canvas.errors")
    try:
        validate_canvas(
            {
                "schema_version": 1,
                "nodes": [{"id": "n1", "type": SENTINEL, "label": "x"}],
                "edges": [],
            },
            {"nodes": {}, "edges": {}},
        )
    except CanvasValidationError:
        logger.exception("canvas rejected")
    assert "canvas rejected" in caplog.text
    assert SENTINEL not in caplog.text


def test_details_are_path_and_code_pairs_with_snake_case_codes() -> None:
    exc = _raise(
        {
            "schema_version": 1,
            "nodes": [{"id": "n1", "type": "service", "label": ""}],
            "edges": [{"id": "e1", "source": "n1", "target": "n9", "kind": "data_flow"}],
        },
        {"nodes": {"n1": {"x": 2e6, "y": 0}}, "edges": {}},
    )
    dumped = [d.model_dump() for d in exc.details]
    assert dumped == [
        {"path": "semantic_graph.nodes[0].label", "code": "too_short"},
        {"path": "layout.nodes.n1.x", "code": "out_of_range"},
    ]
    assert all(d["code"].replace("_", "").isalpha() and d["code"].islower() for d in dumped)


def test_the_message_states_only_the_count() -> None:
    exc = _raise({"schema_version": 2, "nodes": [], "edges": []}, {"nodes": {}, "edges": {}})
    assert str(exc) == "Canvas validation failed (1 error)."
