"""The per-tool counts of ``tool_executions.result_meta`` (M05 D11; REA-85).

``result_counts`` reads the result text the model saw, after the serializer's
trimming, and returns how many items each part of it held: never a value, a
label or an argument. A failure, or a text that is not a success object, has
no counts. Pure code: no database, no logging.

Counts per tool:

* ``estimate_capacity``: ``fields_computed`` (the result fields present) and
  ``missing_inputs`` (how many inputs were null).
* ``inspect_canvas``: ``node_count`` and ``edge_count`` of the frozen
  revision, and ``<part>_returned`` for each analysis list in the result
  (``cycles``, ``paths``, ``disconnected_nodes``, ``components``,
  ``dependencies`` upstream plus downstream) and for ``labels``.
* ``add_constraint``: ``constraints_staged`` (1 when the result says
  ``staged``).
"""

import json
from typing import Any

from app.interview.tools.contracts import ToolName

# ``inspect_canvas`` result key -> count name.
_CANVAS_LISTS = {
    "cycles": "cycles_returned",
    "paths": "paths_returned",
    "disconnected_node_ids": "disconnected_nodes_returned",
    "components": "components_returned",
}


def result_counts(tool: ToolName, text: str) -> dict[str, int]:
    """The counts of ``text``, a serialized ``ToolResult``; see the module docstring."""
    try:
        envelope = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(envelope, dict) or envelope.get("ok") is not True:
        return {}
    result = envelope.get("result")
    if not isinstance(result, dict):
        return {}
    if tool is ToolName.ESTIMATE_CAPACITY:
        return _capacity(result)
    if tool is ToolName.INSPECT_CANVAS:
        return _canvas(result)
    return {"constraints_staged": 1 if result.get("status") == "staged" else 0}


def _capacity(result: dict[str, Any]) -> dict[str, int]:
    missing = result.get("missing_inputs")
    return {
        "fields_computed": sum(1 for key in result if key != "missing_inputs"),
        "missing_inputs": len(missing) if isinstance(missing, list) else 0,
    }


def _canvas(result: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for key in ("node_count", "edge_count"):
        value = result.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            counts[key] = value
    for key, name in _CANVAS_LISTS.items():
        if isinstance(items := result.get(key), list):
            counts[name] = len(items)
    dependencies = result.get("dependencies")
    if isinstance(dependencies, dict):
        counts["dependencies_returned"] = sum(
            len(items) for items in dependencies.values() if isinstance(items, list)
        )
    if isinstance(labels := result.get("labels"), dict):
        counts["labels_returned"] = len(labels)
    return counts
