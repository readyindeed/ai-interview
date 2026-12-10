"""Pure graph analyses over ``SemanticGraphV1`` (M05 D8; REA-56).

Task decisions approved on 2026-12-09 (REA-56):

* node IDs are ordered by their number (``n2`` before ``n10``), as in M04;
* ``components`` includes single-node components;
* ``cycles``: Johnson's algorithm, at most 10; each cycle starts at its
  lowest-numbered node and does not repeat it at the end; the list is ordered by
  start node, then lexicographically by node numbers (not shortest first);
  ``capped`` says that more cycles exist;
* ``paths``: Yen's k-shortest simple paths, shortest first, ties
  lexicographically by node numbers, at most ``max_paths``, each at most 20
  hops; ``capped`` says that a path exists that is not in the list.

Expected outputs are worked out by hand. For ``cycles`` and ``paths`` they are
also checked against a brute-force enumeration on many small random graphs.
"""

import itertools
import random
import time
from typing import Any

import pytest

from app.canvas.analysis import (
    DEFAULT_MAX_PATHS,
    MAX_CYCLES,
    MAX_PATH_HOPS,
    Connectivity,
    Cycles,
    Dependencies,
    GraphSummary,
    Paths,
    cycles,
    dependencies,
    disconnected_nodes,
    paths,
    summary,
)
from app.canvas.schemas import MAX_EDGES, MAX_NODES, SemanticGraphV1

type Edge = tuple[int, int] | tuple[int, int, str]


def build(
    nodes: int | list[int], edges: list[Edge], types: dict[int, str] | None = None
) -> SemanticGraphV1:
    """A graph with nodes ``n<i>`` and edges ``(source, target[, kind])`` in that order."""
    ids = list(range(1, nodes + 1)) if isinstance(nodes, int) else nodes
    types = types or {}
    data: dict[str, Any] = {
        "schema_version": 1,
        "nodes": [
            {"id": f"n{i}", "type": types.get(i, "service"), "label": f"Node {i}"} for i in ids
        ],
        "edges": [],
    }
    for number, edge in enumerate(edges, start=1):
        kind = edge[2] if len(edge) == 3 else "sync_request"
        data["edges"].append(
            {"id": f"e{number}", "source": f"n{edge[0]}", "target": f"n{edge[1]}", "kind": kind}
        )
    return SemanticGraphV1.model_validate(data)


def n(*numbers: int) -> tuple[str, ...]:
    return tuple(f"n{i}" for i in numbers)


# --- The fixture graphs ------------------------------------------------------------------

EMPTY = build(0, [])
SINGLE = build(1, [])
CHAIN = build(4, [(1, 2), (2, 3), (3, 4)])
DIAMOND = build(4, [(1, 2), (1, 3), (2, 4), (3, 4)])
# n1 -> n2 -> n3 -> n1 and n4 <-> n5, joined by n3 -> n4.
TWO_CYCLES = build(5, [(1, 2), (2, 3), (3, 1), (3, 4), (4, 5), (5, 4)])
# n1 -> n2, an island n3 -> n4, and n5 with no edge.
ISLAND = build(5, [(1, 2), (3, 4)])


def diamond_chain() -> SemanticGraphV1:
    """The M04 maximum: 100 nodes and 200 edges, every analysis with a known answer.

    33 diamonds in a row. Join ``j`` (0 to 33) is node ``1 + 3j``; diamond ``j``
    (1 to 33) has the middle nodes ``3j - 1`` and ``3j`` between joins ``j - 1``
    and ``j``. So n1 -> {n2, n3} -> n4 -> {n5, n6} -> n7 ... -> n100.

    * 132 diamond edges, plus 33 back edges from each join to the join before
      it (n4 -> n1, n7 -> n4, ...): each back edge closes exactly two cycles,
      [join, upper middle, next join] and [join, lower middle, next join].
    * 35 parallel edges of another kind on the first 35 diamond edges, so 200
      edges in all. They connect the same nodes: no new path, no new cycle.

    Every path between two joins passes every join between them, so a back edge
    always leads to a node already on the path: the only simple paths are the
    forward ones, 2**k for k diamonds, each 2k hops long.
    """
    forward: list[Edge] = []
    for j in range(1, 34):
        before, after = 1 + 3 * (j - 1), 1 + 3 * j
        upper, lower = 3 * j - 1, 3 * j
        forward += [(before, upper), (before, lower), (upper, after), (lower, after)]
    back: list[Edge] = [(1 + 3 * j, 1 + 3 * (j - 1)) for j in range(1, 34)]
    parallel: list[Edge] = [(e[0], e[1], "data_flow") for e in forward[:35]]
    types = {i: ("service" if i % 3 == 1 else "cache") for i in range(1, 101)}
    return build(100, forward + back + parallel, types)


DIAMOND_CHAIN = diamond_chain()


def ring_with_chords() -> SemanticGraphV1:
    """100 nodes, 200 edges: n_i -> n_(i+1) and n_i -> n_(i+2), wrapping around.

    Strongly connected, with an astronomical number of simple cycles and paths:
    the stress case for the caps and the time limit.
    """
    edges: list[Edge] = []
    for i in range(1, 101):
        edges.append((i, i % 100 + 1))
        edges.append((i, (i + 1) % 100 + 1))
    return build(100, edges)


RING_WITH_CHORDS = ring_with_chords()


def test_the_limits_are_the_d8_values() -> None:
    assert (MAX_CYCLES, DEFAULT_MAX_PATHS, MAX_PATH_HOPS) == (10, 5, 20)


def test_the_maximum_fixtures_are_the_m04_maximum() -> None:
    for graph in (DIAMOND_CHAIN, RING_WITH_CHORDS):
        assert (len(graph.nodes), len(graph.edges)) == (MAX_NODES, MAX_EDGES) == (100, 200)


# --- summary -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("graph", "expected"),
    [
        (EMPTY, GraphSummary(node_count=0, edge_count=0, node_counts_by_type={})),
        (SINGLE, GraphSummary(node_count=1, edge_count=0, node_counts_by_type={"service": 1})),
        (CHAIN, GraphSummary(node_count=4, edge_count=3, node_counts_by_type={"service": 4})),
        (DIAMOND, GraphSummary(node_count=4, edge_count=4, node_counts_by_type={"service": 4})),
        (
            TWO_CYCLES,
            GraphSummary(node_count=5, edge_count=6, node_counts_by_type={"service": 5}),
        ),
        (ISLAND, GraphSummary(node_count=5, edge_count=2, node_counts_by_type={"service": 5})),
        (
            DIAMOND_CHAIN,
            GraphSummary(
                node_count=100,
                edge_count=200,
                # 34 joins are services, the 66 middle nodes caches.
                node_counts_by_type={"service": 34, "cache": 66},
            ),
        ),
    ],
    ids=["empty", "single", "chain", "diamond", "two_cycles", "island", "max"],
)
def test_summary(graph: SemanticGraphV1, expected: GraphSummary) -> None:
    assert summary(graph) == expected


def test_type_counts_follow_the_m04_type_order_and_list_only_present_types() -> None:
    graph = build(4, [], types={1: "worker", 2: "client", 3: "database", 4: "client"})
    assert list(summary(graph).node_counts_by_type.items()) == [
        ("client", 2),
        ("worker", 1),
        ("database", 1),
    ]


# --- disconnected_nodes ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("graph", "expected"),
    [
        (EMPTY, Connectivity(disconnected_node_ids=(), components=())),
        (SINGLE, Connectivity(disconnected_node_ids=n(1), components=(n(1),))),
        (CHAIN, Connectivity(disconnected_node_ids=(), components=(n(1, 2, 3, 4),))),
        (DIAMOND, Connectivity(disconnected_node_ids=(), components=(n(1, 2, 3, 4),))),
        (TWO_CYCLES, Connectivity(disconnected_node_ids=(), components=(n(1, 2, 3, 4, 5),))),
        (
            ISLAND,
            Connectivity(disconnected_node_ids=n(5), components=(n(1, 2), n(3, 4), n(5))),
        ),
        (
            DIAMOND_CHAIN,
            Connectivity(disconnected_node_ids=(), components=(n(*range(1, 101)),)),
        ),
    ],
    ids=["empty", "single", "chain", "diamond", "two_cycles", "island", "max"],
)
def test_disconnected_nodes(graph: SemanticGraphV1, expected: Connectivity) -> None:
    assert disconnected_nodes(graph) == expected


def test_components_are_weak_and_ordered_by_node_number() -> None:
    # n10 -> n2 joins them against the edge direction; n9 and n3 are alone.
    graph = build([2, 3, 9, 10, 11], [(10, 2), (11, 10)])
    assert disconnected_nodes(graph) == Connectivity(
        disconnected_node_ids=n(3, 9),
        components=(n(2, 10, 11), n(3), n(9)),
    )


# --- cycles ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("graph", "expected"),
    [
        (EMPTY, Cycles(cycles=(), capped=False)),
        (SINGLE, Cycles(cycles=(), capped=False)),
        (CHAIN, Cycles(cycles=(), capped=False)),
        (DIAMOND, Cycles(cycles=(), capped=False)),
        (TWO_CYCLES, Cycles(cycles=(n(1, 2, 3), n(4, 5)), capped=False)),
        (ISLAND, Cycles(cycles=(), capped=False)),
        (
            DIAMOND_CHAIN,
            # 66 cycles; the first 10 in order.
            Cycles(
                cycles=(
                    n(1, 2, 4),
                    n(1, 3, 4),
                    n(4, 5, 7),
                    n(4, 6, 7),
                    n(7, 8, 10),
                    n(7, 9, 10),
                    n(10, 11, 13),
                    n(10, 12, 13),
                    n(13, 14, 16),
                    n(13, 15, 16),
                ),
                capped=True,
            ),
        ),
    ],
    ids=["empty", "single", "chain", "diamond", "two_cycles", "island", "max"],
)
def test_cycles(graph: SemanticGraphV1, expected: Cycles) -> None:
    assert cycles(graph) == expected


def test_a_cycle_starts_at_its_lowest_numbered_node() -> None:
    graph = build([3, 10, 20], [(20, 3), (3, 10), (10, 20)])
    assert cycles(graph) == Cycles(cycles=(n(3, 10, 20),), capped=False)


def test_cycles_are_ordered_by_start_node_then_lexicographically_not_by_length() -> None:
    # From n1: the long cycle n1 n2 n3 n4 comes before the short n1 n5.
    graph = build(5, [(1, 2), (2, 3), (3, 4), (4, 1), (1, 5), (5, 1), (2, 1)])
    assert cycles(graph).cycles == (n(1, 2), n(1, 2, 3, 4), n(1, 5))


def test_parallel_edges_of_another_kind_make_no_extra_cycle() -> None:
    graph = build(2, [(1, 2), (2, 1), (1, 2, "async_message")])
    assert cycles(graph) == Cycles(cycles=(n(1, 2),), capped=False)


def test_exactly_ten_cycles_are_not_capped() -> None:
    # Ten separate two-node cycles.
    graph = build(20, [edge for i in range(1, 20, 2) for edge in ((i, i + 1), (i + 1, i))])
    result = cycles(graph)
    assert (len(result.cycles), result.capped) == (10, False)


def test_eleven_cycles_are_capped_at_ten() -> None:
    graph = build(22, [edge for i in range(1, 22, 2) for edge in ((i, i + 1), (i + 1, i))])
    result = cycles(graph)
    assert result.capped is True
    assert result.cycles == tuple(n(i, i + 1) for i in range(1, 20, 2))


def test_a_huge_number_of_cycles_stays_capped_at_ten() -> None:
    result = cycles(RING_WITH_CHORDS)
    assert (len(result.cycles), result.capped) == (10, True)
    for cycle in result.cycles:
        assert cycle[0] == "n1"
        assert len(set(cycle)) == len(cycle)


# --- paths ---------------------------------------------------------------------------------


def test_paths_on_the_small_fixtures() -> None:
    assert paths(SINGLE, "n1", "n1") == Paths(paths=(n(1),), capped=False)
    assert paths(CHAIN, "n1", "n4") == Paths(paths=(n(1, 2, 3, 4),), capped=False)
    assert paths(CHAIN, "n4", "n1") == Paths(paths=(), capped=False)
    assert paths(DIAMOND, "n1", "n4") == Paths(paths=(n(1, 2, 4), n(1, 3, 4)), capped=False)
    assert paths(TWO_CYCLES, "n1", "n5") == Paths(paths=(n(1, 2, 3, 4, 5),), capped=False)
    assert paths(TWO_CYCLES, "n5", "n2") == Paths(paths=(), capped=False)
    assert paths(ISLAND, "n1", "n4") == Paths(paths=(), capped=False)


def test_paths_are_shortest_first_with_ties_by_node_number() -> None:
    # n1 -> n10 -> n4 and n1 -> n2 -> n4 tie at 2 hops: n2 < n10 by number.
    graph = build([1, 2, 3, 4, 10], [(1, 10), (10, 4), (1, 2), (2, 4), (1, 3), (3, 2), (1, 4)])
    assert paths(graph, "n1", "n4") == Paths(
        paths=(n(1, 4), n(1, 2, 4), n(1, 10, 4), n(1, 3, 2, 4)), capped=False
    )


def test_paths_on_the_maximum_fixture() -> None:
    # Seven diamonds between n1 and n22: 128 paths of 14 hops. Upper (smaller)
    # middle nodes first, so the order counts in binary from the last diamond.
    def path(bits: str) -> tuple[str, ...]:
        nodes = [1]
        for j, bit in enumerate(bits, start=1):
            nodes += [3 * j - 1 + int(bit), 1 + 3 * j]
        return n(*nodes)

    assert paths(DIAMOND_CHAIN, "n1", "n22") == Paths(
        paths=tuple(path(f"{i:07b}") for i in range(5)), capped=True
    )
    assert paths(DIAMOND_CHAIN, "n1", "n22", max_paths=10).paths == tuple(
        path(f"{i:07b}") for i in range(10)
    )
    # The back edges lead only to nodes already on the path.
    assert paths(DIAMOND_CHAIN, "n4", "n1") == Paths(paths=(n(4, 1),), capped=False)


def test_twenty_hops_is_the_longest_path_returned() -> None:
    # n1 -> n31: ten diamonds, 20 hops. n1 -> n34: eleven diamonds, 22 hops.
    within = paths(DIAMOND_CHAIN, "n1", "n31", max_paths=1)
    assert len(within.paths) == 1
    assert len(within.paths[0]) - 1 == MAX_PATH_HOPS
    assert paths(DIAMOND_CHAIN, "n1", "n34") == Paths(paths=(), capped=True)
    assert paths(DIAMOND_CHAIN, "n1", "n100") == Paths(paths=(), capped=True)


def test_a_path_over_twenty_hops_on_a_chain_is_capped() -> None:
    chain = build(22, [(i, i + 1) for i in range(1, 22)])
    assert paths(chain, "n1", "n21") == Paths(paths=(n(*range(1, 22)),), capped=False)
    assert paths(chain, "n1", "n22") == Paths(paths=(), capped=True)


def test_shorter_paths_are_kept_when_a_longer_one_is_over_the_hop_cap() -> None:
    chain = build(23, [(i, i + 1) for i in range(1, 23)] + [(1, 23)])
    assert paths(chain, "n1", "n23") == Paths(paths=(n(1, 23),), capped=True)


def test_paths_cap_at_max_paths() -> None:
    assert paths(DIAMOND, "n1", "n4", max_paths=1) == Paths(paths=(n(1, 2, 4),), capped=True)
    assert paths(DIAMOND, "n1", "n4", max_paths=2).capped is False
    result = paths(RING_WITH_CHORDS, "n1", "n30", max_paths=10)
    assert (len(result.paths), result.capped) == (10, True)
    assert all(len(p) - 1 <= MAX_PATH_HOPS for p in result.paths)


def test_parallel_edges_make_no_extra_path() -> None:
    graph = build(2, [(1, 2), (1, 2, "async_message")])
    assert paths(graph, "n1", "n2") == Paths(paths=(n(1, 2),), capped=False)


# --- dependencies ----------------------------------------------------------------------------


def test_dependencies() -> None:
    assert dependencies(SINGLE, "n1") == Dependencies(upstream=(), downstream=())
    assert dependencies(CHAIN, "n2") == Dependencies(upstream=n(1), downstream=n(3))
    assert dependencies(DIAMOND, "n1") == Dependencies(upstream=(), downstream=n(2, 3))
    assert dependencies(DIAMOND, "n4") == Dependencies(upstream=n(2, 3), downstream=())
    assert dependencies(TWO_CYCLES, "n3") == Dependencies(upstream=n(2), downstream=n(1, 4))
    assert dependencies(ISLAND, "n5") == Dependencies(upstream=(), downstream=())
    assert dependencies(DIAMOND_CHAIN, "n4") == Dependencies(
        upstream=n(2, 3, 7), downstream=n(1, 5, 6)
    )


def test_dependencies_are_unique_and_ordered_by_number() -> None:
    graph = build([1, 2, 10, 11], [(10, 1), (2, 1), (10, 1, "async_message"), (1, 11), (1, 2)])
    assert dependencies(graph, "n1") == Dependencies(upstream=n(2, 10), downstream=n(2, 11))


# --- unknown IDs ---------------------------------------------------------------------------


def test_an_unknown_node_id_raises() -> None:
    with pytest.raises(KeyError):
        paths(CHAIN, "n1", "n9")
    with pytest.raises(KeyError):
        paths(CHAIN, "n9", "n1")
    with pytest.raises(KeyError):
        dependencies(CHAIN, "n9")


# --- Brute force ---------------------------------------------------------------------------


def _key(sequence: tuple[str, ...]) -> tuple[int, ...]:
    return tuple(int(node[1:]) for node in sequence)


def _successors(graph: SemanticGraphV1) -> dict[str, set[str]]:
    succ: dict[str, set[str]] = {node.id: set() for node in graph.nodes}
    for edge in graph.edges:
        succ[edge.source].add(edge.target)
    return succ


def _all_cycles(graph: SemanticGraphV1) -> list[tuple[str, ...]]:
    """Every simple cycle once, rotated to its lowest node, in the approved order."""
    succ = _successors(graph)
    ids = [node.id for node in graph.nodes]
    found: set[tuple[str, ...]] = set()
    for size in range(2, len(ids) + 1):
        for chosen in itertools.permutations(ids, size):
            if min(chosen, key=lambda x: int(x[1:])) != chosen[0]:
                continue
            if all(chosen[(i + 1) % size] in succ[chosen[i]] for i in range(size)):
                found.add(chosen)
    return sorted(found, key=_key)


def _all_paths(graph: SemanticGraphV1, source: str, target: str) -> list[tuple[str, ...]]:
    succ = _successors(graph)
    found: list[tuple[str, ...]] = []

    def walk(path: list[str]) -> None:
        if path[-1] == target:
            found.append(tuple(path))
            return
        for nxt in succ[path[-1]]:
            if nxt not in path:
                walk([*path, nxt])

    walk([source])
    return sorted(found, key=lambda p: (len(p), _key(p)))


def _random_graph(rng: random.Random) -> SemanticGraphV1:
    numbers = sorted(rng.sample(range(1, 15), rng.randint(1, 7)))
    pairs = [(a, b) for a in numbers for b in numbers if a != b]
    edges: list[Edge] = list(rng.sample(pairs, rng.randint(0, min(len(pairs), 16))))
    return build(numbers, edges)


@pytest.mark.parametrize("seed", range(300))
def test_cycles_match_a_brute_force_enumeration(seed: int) -> None:
    graph = _random_graph(random.Random(seed))  # noqa: S311  # deterministic test data
    everything = _all_cycles(graph)
    assert cycles(graph) == Cycles(
        cycles=tuple(everything[:MAX_CYCLES]), capped=len(everything) > MAX_CYCLES
    )


@pytest.mark.parametrize("seed", range(300))
def test_paths_match_a_brute_force_enumeration(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311  # deterministic test data
    graph = _random_graph(rng)
    ids = [node.id for node in graph.nodes]
    source, target = rng.choice(ids), rng.choice(ids)
    max_paths = rng.randint(1, 10)
    max_hops = rng.randint(1, 6)
    everything = _all_paths(graph, source, target)
    expected = [p for p in everything if len(p) - 1 <= max_hops][:max_paths]
    assert paths(graph, source, target, max_paths=max_paths, max_hops=max_hops) == Paths(
        paths=tuple(expected), capped=len(everything) > len(expected)
    )


# --- Determinism and time ------------------------------------------------------------------


def _all_analyses(graph: SemanticGraphV1) -> tuple[object, ...]:
    return (
        summary(graph),
        disconnected_nodes(graph),
        cycles(graph),
        paths(graph, "n1", "n30", max_paths=10),
        paths(graph, "n1", "n100", max_paths=10),
        dependencies(graph, "n1"),
    )


@pytest.mark.parametrize("graph", [DIAMOND_CHAIN, RING_WITH_CHORDS], ids=["chain", "ring"])
def test_the_output_is_the_same_across_runs_and_edge_orders(graph: SemanticGraphV1) -> None:
    first = _all_analyses(graph)
    assert _all_analyses(graph) == first
    # The same graph with the edges listed in reverse and renumbered.
    data = graph.model_dump(mode="json")
    data["edges"] = [
        {**edge, "id": f"e{i}"} for i, edge in enumerate(reversed(data["edges"]), start=1)
    ]
    assert _all_analyses(SemanticGraphV1.model_validate(data)) == first


@pytest.mark.parametrize("graph", [DIAMOND_CHAIN, RING_WITH_CHORDS], ids=["chain", "ring"])
def test_the_worst_case_runs_well_under_the_500_ms_timeout(graph: SemanticGraphV1) -> None:
    started = time.perf_counter()
    _all_analyses(graph)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert elapsed_ms < 250, f"{elapsed_ms:.1f} ms"
