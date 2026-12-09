"""``inspect_canvas``: read-only analysis of the turn's frozen canvas (M05 D5, D8, D12; REA-56).

The tool answers questions about the candidate's design with facts computed
from the graph, so the decision model can ground a question in it: which
nodes are disconnected, which cycles and paths exist, what a node depends on.
The graph algorithms live in the canvas module (``app.canvas.analysis``); this
adapter checks the node IDs, runs the requested analyses and shapes the result.

**Which canvas.** Always the turn's frozen revision, never the draft: the
caller passes ``TurnContext.canvas``, which ``load_turn_inputs`` read once per
turn attempt through ``canvas_service.get_turn_revision``
(``turns.canvas_revision_id``). It is the same revision the decision's canvas
projection shows, and a retry sees the revision of the first attempt. The tool
itself reads and writes no database (approved on 2026-12-09, REA-56), so the
executor's 500 ms ``asyncio.timeout`` (D12) can never cancel a query. Like
the other tools it is synchronous; the timeout could not interrupt it, but the
M04 graph limits keep it to a few milliseconds.

**Result** (``ToolSuccess.result``), in this key order, each analysis only when
requested:

| Key | Analysis |
|---|---|
| ``revision_id``, ``node_count``, ``edge_count`` | always |
| ``node_counts_by_type`` | ``summary`` |
| ``disconnected_node_ids``, ``components`` | ``disconnected_nodes`` |
| ``cycles``, ``cycles_capped`` | ``cycles`` (at most 10) |
| ``paths``, ``paths_capped`` | ``paths`` (at most ``max_paths``, null means 5; at most 20 hops) |
| ``dependencies`` (``upstream``, ``downstream``) | ``dependencies`` |
| ``labels`` | ``{node_id: label}`` for the node IDs above, when there are any |

No layout data: ``TurnContext.canvas`` holds the semantic graph only. Labels
are candidate-authored, so a result with ``labels`` sets
``contains_candidate_content`` and the serializer marks it
``data_trust: "untrusted_candidate_content"``. Labels only ever appear as JSON
string values.

**Errors.** No revision for the turn -> ``tool_failed`` with message
``canvas_unavailable``. A node ID argument that is not a node of the revision
-> ``invalid_arguments``; the message names the fields, never the values.
Missing or malformed IDs, and ``paths`` from a node to itself, never get here:
``parse_arguments`` refuses them (T01).

**Fitting the byte cap** (approved on 2026-12-09 and 2026-12-10, REA-56). The
result is fitted to the 4096-byte cap here, not left to the serializer, so that
``labels`` always name exactly the nodes left in the result. A result that fits
is returned whole. Otherwise the analysis lists are emptied and filled again,
in ``_FILL_ORDER``: the targeted answers the model asked for with arguments
first (``dependencies``, ``paths``), then ``cycles``, then the graph-wide
overviews (``disconnected_node_ids``, ``components``). Each list takes its
items in order while the result, labels included, still fits; at the first
item that does not, the list stops and the next one is tried. So every list is
a prefix of the full answer, items are never cut, and an item too large to fit
does not take the room of the smaller ones after it.

Why not the serializer's rule (drop the last item of the list with the most
items): on a large graph a single component of all 100 nodes needs 100
labels, but that list has one item, so the rule drops the requested cycles and
paths first and the result ends far below the cap. ``ToolSuccess.truncated``
tells the serializer to say ``truncated: true``. Counts and ``*_capped`` flags
describe the whole graph and are never trimmed.
"""

import uuid
from typing import Any, Final, Protocol

from app.canvas.analysis import (
    DEFAULT_MAX_PATHS,
    cycles,
    dependencies,
    disconnected_nodes,
    node_number,
    paths,
    summary,
)
from app.canvas.schemas import SemanticGraphV1
from app.interview.tools.contracts import ToolErrorCode, ToolFailure, ToolResult, ToolSuccess
from app.interview.tools.serialization import MAX_TOOL_RESULT_BYTES, encoded_size
from app.interview.tools.specs import INVALID_ARGUMENTS_PREFIX, InspectCanvasArguments

CANVAS_UNAVAILABLE: Final = "canvas_unavailable"
_ID_ARGUMENTS: Final = ("from_node_id", "to_node_id", "node_id")


class FrozenCanvas(Protocol):
    """What the tool needs of ``TurnCanvas`` (``app.interview.service``).

    A protocol, so this module stays free of the service's database imports.
    """

    @property
    def revision_id(self) -> uuid.UUID: ...

    @property
    def graph(self) -> SemanticGraphV1: ...


def inspect_canvas(arguments: InspectCanvasArguments, canvas: FrozenCanvas | None) -> ToolResult:
    """The requested analyses of ``canvas``, fitted to the byte cap."""
    if canvas is None:
        return ToolFailure.of(ToolErrorCode.TOOL_FAILED, CANVAS_UNAVAILABLE)
    graph = canvas.graph
    known = {node.id for node in graph.nodes}
    unknown = [
        name
        for name in _ID_ARGUMENTS
        if (value := getattr(arguments, name)) is not None and value not in known
    ]
    if unknown:
        return ToolFailure.of(
            ToolErrorCode.INVALID_ARGUMENTS,
            f"{INVALID_ARGUMENTS_PREFIX} {', '.join(unknown)}: not a node of the turn's canvas.",
        )
    labels = {node.id: node.label for node in graph.nodes}
    return _fit(_analyse(arguments, canvas.revision_id, graph), labels)


def _analyse(
    arguments: InspectCanvasArguments, revision_id: uuid.UUID, graph: SemanticGraphV1
) -> dict[str, Any]:
    requested = set(arguments.analyses)
    result: dict[str, Any] = {
        "revision_id": str(revision_id),
        "node_count": len(graph.nodes),
        "edge_count": len(graph.edges),
    }
    if "summary" in requested:
        result["node_counts_by_type"] = dict(summary(graph).node_counts_by_type)
    if "disconnected_nodes" in requested:
        connectivity = disconnected_nodes(graph)
        result["disconnected_node_ids"] = list(connectivity.disconnected_node_ids)
        result["components"] = [list(component) for component in connectivity.components]
    if "cycles" in requested:
        found = cycles(graph)
        result["cycles"] = [list(cycle) for cycle in found.cycles]
        result["cycles_capped"] = found.capped
    if "paths" in requested:
        # ``InspectCanvasArguments`` requires both ends for ``paths``.
        from_node_id, to_node_id = arguments.from_node_id, arguments.to_node_id
        if from_node_id is None or to_node_id is None:
            raise ValueError("paths needs from_node_id and to_node_id")
        found_paths = paths(
            graph,
            from_node_id,
            to_node_id,
            max_paths=arguments.max_paths or DEFAULT_MAX_PATHS,
        )
        result["paths"] = [list(path) for path in found_paths.paths]
        result["paths_capped"] = found_paths.capped
    if "dependencies" in requested:
        # ``InspectCanvasArguments`` requires ``node_id`` for ``dependencies``.
        if arguments.node_id is None:
            raise ValueError("dependencies needs node_id")
        found_dependencies = dependencies(graph, arguments.node_id)
        result["dependencies"] = {
            "upstream": list(found_dependencies.upstream),
            "downstream": list(found_dependencies.downstream),
        }
    return result


def _fit(result: dict[str, Any], labels: dict[str, str]) -> ToolSuccess:
    """``result`` with its labels, whole if it fits, else filled up to the byte cap."""
    whole = _with_labels(result, labels, truncated=False)
    if encoded_size(whole) <= MAX_TOOL_RESULT_BYTES:
        return whole
    slots = _lists_in_fill_order(result)
    full = [list(items) for items in slots]
    for items in slots:
        items.clear()
    for items, all_items in zip(slots, full, strict=True):
        for item in all_items:
            items.append(item)
            if encoded_size(_with_labels(result, labels, truncated=True)) > MAX_TOOL_RESULT_BYTES:
                items.pop()
                break
    # With every list empty the result is a few hundred bytes: it always fits.
    return _with_labels(result, labels, truncated=True)


# Targeted answers first, graph-wide overviews last (approved 2026-12-10, REA-56).
_FILL_ORDER: Final = ("paths", "cycles", "disconnected_node_ids", "components")


def _lists_in_fill_order(result: dict[str, Any]) -> list[list[Any]]:
    """The analysis lists of ``result`` itself (not copies), in the fill order."""
    slots: list[list[Any]] = []
    if "dependencies" in result:
        slots += [result["dependencies"]["upstream"], result["dependencies"]["downstream"]]
    slots += [result[key] for key in _FILL_ORDER if key in result]
    return slots


def _with_labels(result: dict[str, Any], labels: dict[str, str], *, truncated: bool) -> ToolSuccess:
    referenced = _node_ids(result)
    body = dict(result)
    if referenced:
        body["labels"] = {
            node_id: labels[node_id] for node_id in sorted(referenced, key=node_number)
        }
    return ToolSuccess(
        result=body, contains_candidate_content=bool(referenced), truncated=truncated
    )


def _node_ids(result: dict[str, Any]) -> set[str]:
    """The node IDs in the analysis lists of ``result``."""
    found: set[str] = set(result.get("disconnected_node_ids", ()))
    for key in ("components", "cycles", "paths"):
        for sequence in result.get(key, ()):
            found.update(sequence)
    direct = result.get("dependencies", {})
    found.update(direct.get("upstream", ()))
    found.update(direct.get("downstream", ()))
    return found
