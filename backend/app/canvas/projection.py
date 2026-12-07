"""The semantic projection: the candidate's canvas as text a model can read (M04 D11; REA-75).

This module only renders. *When* the canvas enters a call, and at which detail
level, is the interview's information policy (``app.interview.context_policy``,
D12); the token target and the degrade loop live with the turn's packing
(``app.interview.workflow.packing``).

**Format, ``projection_version=1`` (D11).** One summary line, then one line per
node, then one line per edge, each sorted by the number in its ID (``n2``
before ``n10``; ``SemanticGraphV1`` already stores them that way)::

    <candidate_canvas revision_no="7" projection_version="1" untrusted="true">
    summary: 3 nodes, 2 edges, disconnected: none
    n1 [client] "Browser"
    n2 [database] "Users DB" {engine:"postgres", replicas:"2"} desc:"Primary store."
    n3 [cache] "Redis"
    e1 n1->n2 [sync_request] "reads"
    e2 n2->n3 [replication]
    </candidate_canvas>

* ``disconnected`` lists the nodes no edge touches, or ``none``. That is the
  only graph analysis here; paths and cycles belong to a later canvas tool.
* Attributes are sorted by key. Keys are safe identifiers (D5), so they are
  written bare; values are JSON strings.
* ``desc:`` (approved for REA-75) carries the description as one JSON string:
  its line breaks become ``\\n``, so every node stays on one line.
* Edges are directed, ``source->target``; the label is optional.

**Detail levels (D12).** ``full``; ``no_descriptions``; ``labels_only`` (no
descriptions and no attributes). IDs, types, labels and edges are never
dropped. ``render_canvas_counts`` is the counts-only view of the earlier
phases: the wrapper and ``summary: N nodes, M edges``.

**Untrusted text.** Every candidate string (labels, attribute values,
descriptions) is a JSON string with ``<``, ``>`` and ``&`` written as the JSON
escapes of code points 003C, 003E and 0026. So the only ``<`` and ``&`` in the
text are the wrapper's own, and nothing a candidate types can close it.
``render_pack`` checks that before it sends the item. This is a different
helper from ``app.context.untrusted.escape_untrusted_text`` (the HTML-style
escaping of messages, briefs and summaries): the projection is already safe,
so ``render_pack`` inserts it without escaping it twice.

**Never included:** coordinates, sizes, handles, the viewport or screenshots.
The function takes the semantic graph only; the layout cannot reach it.
"""

import json
from typing import Literal, get_args

from app.canvas.schemas import Edge, Node, SemanticGraphV1
from app.context.models import ContextItem, Priority

PROJECTION_VERSION = 1
# The context item's id, and so the template variable it fills.
CANVAS_ITEM_ID = "candidate_canvas"
CANVAS_SOURCE = "candidate_canvas"
CLOSING_TAG = "</candidate_canvas>"

type DetailLevel = Literal["full", "no_descriptions", "labels_only"]
# Also the degrade order (D12): each level drops more than the one before.
DETAIL_LEVELS: tuple[DetailLevel, ...] = get_args(DetailLevel.__value__)

_UNSAFE = {"<": "\\u003c", ">": "\\u003e", "&": "\\u0026"}


def _string(text: str) -> str:
    """``text`` as a JSON string that cannot open or close a tag."""
    encoded = json.dumps(text, ensure_ascii=False)
    for char, escape in _UNSAFE.items():
        encoded = encoded.replace(char, escape)
    return encoded


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _wrap(revision_no: int, lines: list[str]) -> str:
    opening = (
        f'<candidate_canvas revision_no="{revision_no}" '
        f'projection_version="{PROJECTION_VERSION}" untrusted="true">'
    )
    return "\n".join([opening, *lines, CLOSING_TAG])


def _summary(graph: SemanticGraphV1) -> str:
    touched = {end for edge in graph.edges for end in (edge.source, edge.target)}
    disconnected = [node.id for node in graph.nodes if node.id not in touched]
    return (
        f"summary: {_count(len(graph.nodes), 'node')}, {_count(len(graph.edges), 'edge')}, "
        f"disconnected: {', '.join(disconnected) or 'none'}"
    )


def _node_line(node: Node, detail_level: DetailLevel) -> str:
    parts = [node.id, f"[{node.type}]", _string(node.label)]
    if detail_level != "labels_only" and node.attributes:
        pairs = ", ".join(
            f"{key}:{_string(node.attributes[key])}" for key in sorted(node.attributes)
        )
        parts.append(f"{{{pairs}}}")
    if detail_level == "full" and node.description is not None:
        parts.append(f"desc:{_string(node.description)}")
    return " ".join(parts)


def _edge_line(edge: Edge) -> str:
    line = f"{edge.id} {edge.source}->{edge.target} [{edge.kind}]"
    return line if edge.label is None else f"{line} {_string(edge.label)}"


def _item(content: str) -> ContextItem:
    return ContextItem(
        id=CANVAS_ITEM_ID,
        priority=Priority.P1,
        role="system",
        content=content,
        trusted=False,
        source=CANVAS_SOURCE,
    )


def render_canvas_context(
    graph: SemanticGraphV1, revision_no: int, detail_level: DetailLevel
) -> ContextItem:
    """The projection of a frozen revision at ``detail_level``: a P1, untrusted item.

    Deterministic: the same graph gives the same bytes. An unknown detail level
    is a programming error (``ValueError``).
    """
    if detail_level not in DETAIL_LEVELS:
        raise ValueError(f"unknown detail level {detail_level!r}")
    lines = [_summary(graph)]
    lines += [_node_line(node, detail_level) for node in graph.nodes]
    lines += [_edge_line(edge) for edge in graph.edges]
    return _item(_wrap(revision_no, lines))


def render_canvas_counts(graph: SemanticGraphV1, revision_no: int) -> ContextItem:
    """Only how many nodes and edges there are (D12, the earlier phases)."""
    counts = f"summary: {_count(len(graph.nodes), 'node')}, {_count(len(graph.edges), 'edge')}"
    return _item(_wrap(revision_no, [counts]))
