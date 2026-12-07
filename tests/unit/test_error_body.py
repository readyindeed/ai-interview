"""The M00 D6 error body and its optional ``details`` list (M04 D8; REA-41)."""

import json

from app.api.errors import ErrorDetailEntry, error_response


def _body(response: object) -> object:
    return json.loads(response.body)  # type: ignore[attr-defined]


def test_an_error_without_details_has_no_details_key() -> None:
    response = error_response(404, "not_found", "Not Found")
    assert _body(response) == {"error": {"code": "not_found", "message": "Not Found"}}


def test_details_are_path_and_code_pairs() -> None:
    response = error_response(
        422,
        "invalid_canvas_graph",
        "Canvas validation failed.",
        details=[
            ErrorDetailEntry(path="semantic_graph.edges[3].target", code="unknown_node_ref"),
            ErrorDetailEntry(path="", code="invalid_json"),
        ],
    )
    assert response.status_code == 422
    assert _body(response) == {
        "error": {
            "code": "invalid_canvas_graph",
            "message": "Canvas validation failed.",
            "details": [
                {"path": "semantic_graph.edges[3].target", "code": "unknown_node_ref"},
                {"path": "", "code": "invalid_json"},
            ],
        }
    }


def test_an_empty_details_list_is_kept() -> None:
    response = error_response(422, "invalid_canvas_graph", "x", details=[])
    assert _body(response) == {
        "error": {"code": "invalid_canvas_graph", "message": "x", "details": []}
    }
