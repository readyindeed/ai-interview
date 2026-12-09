"""Graph analyses for the ``inspect_canvas`` tool (M05 D8; REA-56).

Pure functions over a validated ``SemanticGraphV1``: no I/O, no layout, no new
dependency. The canvas module owns the graph, so the analyses live here; the
tool adapter (``app.interview.tools.canvas_inspection``) only picks and shapes
them.

| Function | Answer |
|---|---|
| ``summary`` | node and edge counts, node counts by type |
| ``disconnected_nodes`` | nodes no edge touches, and the weakly connected components |
| ``cycles`` | directed simple cycles, at most ``MAX_CYCLES`` |
| ``paths`` | directed simple paths between two nodes, shortest first |
| ``dependencies`` | the direct upstream and downstream nodes of one node |

**Order.** Node IDs are compared by their number (``n2`` before ``n10``), as
everywhere in M04. Every list is sorted that way, so equal graphs give equal
answers whatever the order of their edges.

**Edges.** Directed, ``source -> target``. Two edges between the same nodes with
different kinds count as one connection: the analyses are about which nodes
reach which, not about kinds.

**Bounds** (task decisions approved on 2026-12-09, REA-56). A graph of 100 nodes
and 200 edges (M04) can hold an astronomical number of cycles and paths, so
listing them all and sorting is not an option:

* ``cycles`` uses Johnson's algorithm (1975) and stops after ``MAX_CYCLES``
  (plus one more, to know whether the list is ``capped``). Each cycle starts
  at its lowest-numbered node and does not repeat it at the end; the list is
  ordered by that start node, then lexicographically. Not shortest first.
* ``paths`` uses Yen's k-shortest simple paths (1971): it finds the shortest
  path, then the next one by deviating from the paths found so far, so it
  never lists more than ``max_paths + 1`` paths. Shortest first, ties
  lexicographically; a path is at most ``MAX_PATH_HOPS`` hops.

Both do work bounded by a polynomial in the graph size for each cycle or path
they return. The ``inspect_canvas`` timeout (500 ms, M05 D12) cannot interrupt
this synchronous code; these bounds keep it far below that
(``tests/unit/test_canvas_analysis.py`` times the worst cases).
"""

import heapq
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from app.canvas.schemas import NODE_TYPES, SemanticGraphV1

MAX_CYCLES: Final = 10
DEFAULT_MAX_PATHS: Final = 5
MAX_PATH_HOPS: Final = 20


@dataclass(frozen=True)
class GraphSummary:
    node_count: int
    edge_count: int
    # Only the types present, in the M04 type order.
    node_counts_by_type: Mapping[str, int]


@dataclass(frozen=True)
class Connectivity:
    # Nodes with no incident edge.
    disconnected_node_ids: tuple[str, ...]
    # Weakly connected components (edge direction ignored), single nodes
    # included, each sorted, ordered by their first node.
    components: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class Cycles:
    cycles: tuple[tuple[str, ...], ...]
    # True when the graph has more cycles than were returned.
    capped: bool


@dataclass(frozen=True)
class Paths:
    # Each path lists its nodes from start to end; hops = nodes - 1.
    paths: tuple[tuple[str, ...], ...]
    # True when a simple path exists that is not in ``paths`` (over the count
    # or over the hop cap).
    capped: bool


@dataclass(frozen=True)
class Dependencies:
    # Sources of edges into the node.
    upstream: tuple[str, ...]
    # Targets of edges out of the node.
    downstream: tuple[str, ...]


def node_number(node_id: str) -> int:
    """The sort key of a node ID: ``"n10"`` -> 10."""
    return int(node_id[1:])


def _sorted(ids: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(ids, key=node_number))


def _path_key(path: tuple[str, ...]) -> tuple[int, tuple[int, ...]]:
    """Shortest first, then lexicographically by node number."""
    return len(path), tuple(node_number(node) for node in path)


class _Graph:
    """Successor and predecessor lists, each sorted by node number, without repeats."""

    def __init__(self, graph: SemanticGraphV1) -> None:
        # ``SemanticGraphV1`` keeps its nodes sorted by number.
        self.nodes: tuple[str, ...] = tuple(node.id for node in graph.nodes)
        succ: dict[str, set[str]] = {node: set() for node in self.nodes}
        pred: dict[str, set[str]] = {node: set() for node in self.nodes}
        for edge in graph.edges:
            succ[edge.source].add(edge.target)
            pred[edge.target].add(edge.source)
        self.succ = {node: _sorted(targets) for node, targets in succ.items()}
        self.pred = {node: _sorted(sources) for node, sources in pred.items()}

    def require(self, node_id: str) -> None:
        if node_id not in self.succ:
            raise KeyError(node_id)


# --- summary and connectivity ------------------------------------------------------------


def summary(graph: SemanticGraphV1) -> GraphSummary:
    counts = {node_type: 0 for node_type in NODE_TYPES}
    for node in graph.nodes:
        counts[node.type] += 1
    return GraphSummary(
        node_count=len(graph.nodes),
        edge_count=len(graph.edges),
        node_counts_by_type={node_type: count for node_type, count in counts.items() if count},
    )


def disconnected_nodes(graph: SemanticGraphV1) -> Connectivity:
    g = _Graph(graph)
    disconnected = tuple(node for node in g.nodes if not g.succ[node] and not g.pred[node])
    seen: set[str] = set()
    components: list[tuple[str, ...]] = []
    # Nodes in number order: each component is found from its lowest node, so
    # the components come out ordered by their first node.
    for start in g.nodes:
        if start in seen:
            continue
        seen.add(start)
        component = [start]
        queue = deque([start])
        while queue:
            node = queue.popleft()
            for other in (*g.succ[node], *g.pred[node]):
                if other not in seen:
                    seen.add(other)
                    component.append(other)
                    queue.append(other)
        components.append(_sorted(component))
    return Connectivity(disconnected_node_ids=disconnected, components=tuple(components))


def dependencies(graph: SemanticGraphV1, node_id: str) -> Dependencies:
    """Raises ``KeyError`` when ``node_id`` is not in the graph."""
    g = _Graph(graph)
    g.require(node_id)
    return Dependencies(upstream=g.pred[node_id], downstream=g.succ[node_id])


# --- cycles (Johnson) --------------------------------------------------------------------


def cycles(graph: SemanticGraphV1, limit: int = MAX_CYCLES) -> Cycles:
    """At most ``limit`` simple cycles, in the order described in the module docstring."""
    g = _Graph(graph)
    found: list[tuple[str, ...]] = []
    # One more than the limit tells whether the list is capped.
    wanted = limit + 1
    for index, start in enumerate(g.nodes):
        # Cycles whose lowest node is ``start`` use only nodes from ``start`` on,
        # and only those that can both reach ``start`` and be reached from it.
        allowed = frozenset(g.nodes[index:])
        component = _strongly_connected_with(g, start, allowed)
        if len(component) > 1:
            _circuits_from(g, start, component, found, wanted)
        if len(found) >= wanted:
            break
    return Cycles(cycles=tuple(found[:limit]), capped=len(found) > limit)


def _reachable(
    start: str, neighbours: Mapping[str, tuple[str, ...]], allowed: frozenset[str]
) -> set[str]:
    seen = {start}
    queue = deque([start])
    while queue:
        for other in neighbours[queue.popleft()]:
            if other in allowed and other not in seen:
                seen.add(other)
                queue.append(other)
    return seen


def _strongly_connected_with(g: _Graph, start: str, allowed: frozenset[str]) -> frozenset[str]:
    """The nodes of ``allowed`` on some cycle through ``start``: reachable both ways."""
    return frozenset(_reachable(start, g.succ, allowed) & _reachable(start, g.pred, allowed))


def _circuits_from(
    g: _Graph, start: str, component: frozenset[str], found: list[tuple[str, ...]], wanted: int
) -> None:
    """Johnson's search for the cycles through ``start`` inside ``component``.

    A depth-first search from ``start`` with successors in number order, so the
    cycles come out lexicographically. A node that led to no cycle stays
    ``blocked`` until a node it depends on (``waiting``) is unblocked; this is
    what keeps the search from walking the same dead ends again and again.
    Recursion depth is at most the component size (100 nodes).
    """
    blocked: set[str] = set()
    waiting: dict[str, set[str]] = {node: set() for node in component}
    stack: list[str] = []

    def unblock(node: str) -> None:
        pending = [node]
        while pending:
            current = pending.pop()
            if current in blocked:
                blocked.discard(current)
                pending.extend(waiting[current])
                waiting[current].clear()

    def circuit(node: str) -> bool:
        closed = False
        stack.append(node)
        blocked.add(node)
        for nxt in g.succ[node]:
            if len(found) >= wanted:
                break
            if nxt not in component:
                continue
            if nxt == start:
                found.append(tuple(stack))
                closed = True
            elif nxt not in blocked and circuit(nxt):
                closed = True
        if closed:
            unblock(node)
        else:
            for nxt in g.succ[node]:
                if nxt in component:
                    waiting[nxt].add(node)
        stack.pop()
        return closed

    circuit(start)


# --- paths (Yen) -------------------------------------------------------------------------


def paths(
    graph: SemanticGraphV1,
    from_node_id: str,
    to_node_id: str,
    max_paths: int = DEFAULT_MAX_PATHS,
    max_hops: int = MAX_PATH_HOPS,
) -> Paths:
    """At most ``max_paths`` simple paths of at most ``max_hops`` hops, shortest first.

    Raises ``KeyError`` when an end is not in the graph. The same node at both
    ends gives the single path of zero hops (the tool refuses that request
    before it gets here).

    Yen's algorithm: ``found`` holds the paths in order. For the next one, each
    node of the last path found is tried as a *spur node*: keep the path up to
    it (the *root*), forbid the edges that paths already found take from the
    same root and the root's other nodes, and add the best rest of the way.
    The best of all such candidates is the next path. Each candidate comes from
    ``_best_path``, which returns the shortest path and, among equally short
    ones, the lexicographically smallest, so the order is exact.
    """
    g = _Graph(graph)
    g.require(from_node_id)
    g.require(to_node_id)
    first = _best_path(g, from_node_id, to_node_id, frozenset(), frozenset())
    if first is None:
        return Paths(paths=(), capped=False)
    found: list[tuple[str, ...]] = [first]
    candidates: list[tuple[tuple[int, tuple[int, ...]], tuple[str, ...]]] = []
    known: set[tuple[str, ...]] = {first}
    # One more than ``max_paths`` tells whether the list is capped.
    while len(found) <= max_paths and len(found[-1]) - 1 <= max_hops:
        last = found[-1]
        for i in range(len(last) - 1):
            root = last[: i + 1]
            spur = last[i]
            banned_edges = frozenset(
                (path[i], path[i + 1])
                for path in found
                if len(path) > i + 1 and path[: i + 1] == root
            )
            banned_nodes = frozenset(root[:-1])
            rest = _best_path(g, spur, to_node_id, banned_nodes, banned_edges)
            if rest is not None:
                candidate = root[:-1] + rest
                if candidate not in known:
                    known.add(candidate)
                    heapq.heappush(candidates, (_path_key(candidate), candidate))
        if not candidates:
            break
        found.append(heapq.heappop(candidates)[1])
    within = [path for path in found if len(path) - 1 <= max_hops]
    returned = tuple(within[:max_paths])
    return Paths(paths=returned, capped=len(found) > len(returned))


def _best_path(
    g: _Graph,
    source: str,
    target: str,
    banned_nodes: frozenset[str],
    banned_edges: frozenset[tuple[str, str]],
) -> tuple[str, ...] | None:
    """The shortest path, lexicographically smallest among the shortest, or ``None``.

    A breadth-first search backwards from ``target`` gives every node's
    distance to it. Walking forwards from ``source``, the smallest-numbered
    successor one step closer is always on a shortest path, so taking it at
    every step gives the lexicographically smallest one. Distances fall by one
    at each step, so the path never repeats a node.
    """
    if source in banned_nodes:
        return None
    distance = {target: 0}
    queue = deque([target])
    while queue:
        node = queue.popleft()
        for prev in g.pred[node]:
            if prev in distance or prev in banned_nodes or (prev, node) in banned_edges:
                continue
            distance[prev] = distance[node] + 1
            queue.append(prev)
    if source not in distance:
        return None
    path = [source]
    node = source
    while node != target:
        node = next(
            nxt
            for nxt in g.succ[node]
            if distance.get(nxt) == distance[node] - 1
            and nxt not in banned_nodes
            and (node, nxt) not in banned_edges
        )
        path.append(node)
    return tuple(path)
