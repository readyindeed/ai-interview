"""The two canvas models and their validation (M04 D3-D6, D8; REA-22).

* ``SemanticGraphV1`` is what the AI may read: typed nodes, directed edges,
  labels and attributes. No positions.
* ``CanvasLayoutV1`` is what only the UI uses: positions, sizes and edge
  handles, keyed by the same IDs. It never reaches a model.

``validate_canvas`` checks both and the rule that joins them (layout keys are a
subset of the graph IDs). Every failure becomes a ``{path, code}`` pair with a
stable snake_case code, for example ``semantic_graph.edges[3].target`` /
``unknown_node_ref``. The API returns these as ``error.details`` (D8).

Why not Pydantic's error list as is: its messages and ``input_value`` repeat the
submitted text, and labels are private candidate data (D14). The codes here are
built from the error *type* and *location* only, and the Pydantic error is never
attached to the raised exception, so not even a logged traceback contains a label.

Validation runs in two stages. Pydantic checks fields (types, lengths, patterns,
unknown fields); only if they are valid do the graph rules run (duplicate IDs,
references, self-loops, duplicate edges). So a graph with a bad field reports
the field first and its reference errors on the next attempt.

After validation, nodes and edges are sorted by the number in their ID (n2
before n10). Equal graphs then dump to equal JSON, which the revision dedup
(D7) compares through ``content_hash``. Error paths still use the submitted
order, because they are computed before sorting.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal, Self, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from pydantic_core import ErrorDetails, PydanticCustomError

SCHEMA_VERSION = 1
MAX_NODES = 100
MAX_EDGES = 200
MAX_ATTRIBUTES = 8
MAX_COORDINATE = 1e6
MAX_SIZE = 1e4

# D3. ``[0-9]``, not ``\d``: ``\d`` also matches non-ASCII digits (e.g. Arabic-Indic).
NodeId = Annotated[str, StringConstraints(pattern=r"^n[1-9][0-9]{0,3}$")]
EdgeId = Annotated[str, StringConstraints(pattern=r"^e[1-9][0-9]{0,3}$")]

# D4, exactly as listed.
NodeType = Literal[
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
]
EdgeKind = Literal["sync_request", "async_message", "data_flow", "replication"]
NODE_TYPES: tuple[str, ...] = get_args(NodeType)
EDGE_KINDS: tuple[str, ...] = get_args(EdgeKind)

# -- text rules (D5; refined on REA-22, 2026-12-06) ----------------------------------

# Line breaks get their own code. "\n" is allowed in descriptions only; the
# others are rejected everywhere ("\r" and NEL are also control characters).
_LINE_BREAKS = frozenset("\n\r\u2028\u2029")


def _nfc(value: object) -> object:
    """Runs before the length check, so a limit counts composed characters."""
    return unicodedata.normalize("NFC", value) if isinstance(value, str) else value


def _check_characters(value: str, *, allow_lf: bool) -> str:
    # Messages are fixed text: the offending value is never part of an error.
    for char in value:
        if char == "\n" and allow_lf:
            continue
        if char in _LINE_BREAKS:
            raise PydanticCustomError("newline_not_allowed", "Line breaks are not allowed here.")
        category = unicodedata.category(char)
        # Category Cc: C0, DEL and C1 controls, which includes tab and NUL.
        # Format characters (Cf, e.g. the zero-width joiner in emoji) are allowed.
        if category == "Cc":
            raise PydanticCustomError("control_character", "Control characters are not allowed.")
        # Category Cs: a lone surrogate, e.g. from a JSON "\ud800" escape. UTF-8
        # cannot encode it, so canonical JSON and PostgreSQL would fail later.
        if category == "Cs":
            raise PydanticCustomError("invalid_character", "Invalid character.")
    return value


def _single_line(value: str) -> str:
    return _check_characters(value, allow_lf=False)


def _multi_line(value: str) -> str:
    return _check_characters(value, allow_lf=True)


# NFC first, then the length (1 to N characters, no stripping), then the characters.
Label = Annotated[
    str,
    BeforeValidator(_nfc),
    StringConstraints(min_length=1, max_length=60),
    AfterValidator(_single_line),
]
Description = Annotated[
    str,
    BeforeValidator(_nfc),
    StringConstraints(min_length=1, max_length=280),
    AfterValidator(_multi_line),
]
AttributeValue = Annotated[
    str,
    BeforeValidator(_nfc),
    StringConstraints(min_length=1, max_length=100),
    AfterValidator(_single_line),
]
AttributeKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
# Handle IDs come from our own editor, so the pattern is narrow (REA-22).
Handle = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,32}$")]


def _schema_version_1(value: object) -> object:
    # ``Literal[1]`` alone would accept True and 1.0, which equal 1 in Python.
    if type(value) is not int or value != SCHEMA_VERSION:
        raise PydanticCustomError("unsupported_schema_version", "Unsupported schema version.")
    return value


class _CanvasModel(BaseModel):
    # Strict: "1" is not a number and True is not 1. Floats accept ints.
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


# -- semantic graph (D5) -----------------------------------------------------------------


class Node(_CanvasModel):
    id: NodeId
    type: NodeType
    label: Label
    description: Description | None = None
    attributes: dict[AttributeKey, AttributeValue] = Field(
        default_factory=dict, max_length=MAX_ATTRIBUTES
    )


class Edge(_CanvasModel):
    """Always directed: ``source`` -> ``target``."""

    id: EdgeId
    source: NodeId
    target: NodeId
    kind: EdgeKind
    label: Label | None = None


def _id_number(item: Node | Edge) -> int:
    return int(item.id[1:])


class SemanticGraphV1(_CanvasModel):
    """The graph the AI may read (D5). Raises ``CanvasValidationError`` for a
    graph rule, with paths relative to the graph (``edges[0]``)."""

    schema_version: Annotated[Literal[1], BeforeValidator(_schema_version_1)]
    # JSON gives lists; ``strict=False`` lets a list fill the tuple. The items
    # are models with their own strict config.
    nodes: tuple[Node, ...] = Field(max_length=MAX_NODES, strict=False)
    edges: tuple[Edge, ...] = Field(max_length=MAX_EDGES, strict=False)

    @model_validator(mode="after")
    def _graph_rules(self) -> Self:
        issues = _graph_issues(self.nodes, self.edges)
        if issues:
            # Not a ValueError, so Pydantic lets it through with its exact paths.
            raise CanvasValidationError(issues)
        # The model is frozen, so the sorted tuples are set the low-level way.
        # Sorting here (and not in a field validator) keeps the error paths
        # above in the submitted order.
        object.__setattr__(self, "nodes", tuple(sorted(self.nodes, key=_id_number)))
        object.__setattr__(self, "edges", tuple(sorted(self.edges, key=_id_number)))
        return self


def _graph_issues(nodes: Sequence[Node], edges: Sequence[Edge]) -> list[CanvasErrorDetail]:
    issues: list[CanvasErrorDetail] = []
    node_ids: set[str] = set()
    for index, node in enumerate(nodes):
        if node.id in node_ids:
            issues.append(CanvasErrorDetail(path=f"nodes[{index}].id", code="duplicate_id"))
        node_ids.add(node.id)

    edge_ids: set[str] = set()
    connections: set[tuple[str, str, str]] = set()
    for index, edge in enumerate(edges):
        at = f"edges[{index}]"
        if edge.id in edge_ids:
            issues.append(CanvasErrorDetail(path=f"{at}.id", code="duplicate_id"))
        edge_ids.add(edge.id)
        for end in ("source", "target"):
            if getattr(edge, end) not in node_ids:
                issues.append(CanvasErrorDetail(path=f"{at}.{end}", code="unknown_node_ref"))
        connection = (edge.source, edge.target, edge.kind)
        if edge.source == edge.target:
            issues.append(CanvasErrorDetail(path=at, code="self_loop"))
        elif connection in connections:
            issues.append(CanvasErrorDetail(path=at, code="duplicate_edge"))
        connections.add(connection)
    return issues


# -- layout (D6) ------------------------------------------------------------------------


class NodeLayout(_CanvasModel):
    x: float = Field(ge=-MAX_COORDINATE, le=MAX_COORDINATE, allow_inf_nan=False)
    y: float = Field(ge=-MAX_COORDINATE, le=MAX_COORDINATE, allow_inf_nan=False)
    w: float | None = Field(default=None, gt=0, le=MAX_SIZE, allow_inf_nan=False)
    h: float | None = Field(default=None, gt=0, le=MAX_SIZE, allow_inf_nan=False)


class EdgeLayout(_CanvasModel):
    source_handle: Handle | None = None
    target_handle: Handle | None = None


class CanvasLayoutV1(_CanvasModel):
    """UI-only data (D6). Missing entries are allowed; the editor places them.
    It has no schema version of its own: the stored row's version covers both."""

    nodes: dict[NodeId, NodeLayout] = Field(max_length=MAX_NODES)
    edges: dict[EdgeId, EdgeLayout] = Field(max_length=MAX_EDGES)


# -- errors (D8) -----------------------------------------------------------------------


class CanvasErrorDetail(BaseModel):
    """One ``error.details`` entry. Neither field ever holds candidate text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    code: str


class CanvasValidationError(Exception):
    """A graph or layout failed validation. ``details`` is the whole result."""

    def __init__(self, details: Sequence[CanvasErrorDetail]) -> None:
        self.details: tuple[CanvasErrorDetail, ...] = tuple(details)
        count = len(self.details)
        super().__init__(f"Canvas validation failed ({count} error{'' if count == 1 else 's'}).")


# A location part is shown only if it looks like a field name, attribute key or
# ID. Anything else (an unknown field or a bad map key, which is candidate
# text) becomes "*".
_SAFE_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_RANGE_ERRORS = frozenset({"greater_than", "greater_than_equal", "less_than", "less_than_equal"})
_CUSTOM_CODES = frozenset(
    {"control_character", "newline_not_allowed", "invalid_character", "unsupported_schema_version"}
)


def _too_long_code(loc: tuple[int | str, ...]) -> str:
    """Decided by location, not by name: an attribute may be called "nodes" too.

    The graph and the layout both have ``nodes`` and ``edges`` at their root.
    """
    if loc == ("nodes",):
        return "too_many_nodes"
    if loc == ("edges",):
        return "too_many_edges"
    if len(loc) == 3 and loc[0] == "nodes" and isinstance(loc[1], int) and loc[2] == "attributes":
        return "too_many_attributes"
    return "too_long"  # a string


def _join(prefix: str, path: str) -> str:
    if not path:
        return prefix
    return f"{prefix}{path}" if path.startswith("[") else f"{prefix}.{path}"


def _path(prefix: str, loc: tuple[int | str, ...]) -> str:
    path = prefix
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        elif part != "[key]":  # Pydantic's marker for "the key itself failed"
            path = _join(path, part if _SAFE_NAME.fullmatch(part) else "*")
    return path


def _code(error: ErrorDetails) -> str:
    """Pydantic error type and location -> our stable code. Never the message."""
    kind = error["type"]
    loc = error["loc"]
    names = [part for part in loc if isinstance(part, str) and part != "[key]"]
    field = names[-1] if names else ""
    if kind in _CUSTOM_CODES:
        return kind
    if kind == "extra_forbidden":
        return "unknown_field"
    if kind == "missing":
        return "missing_field"
    if kind == "literal_error":
        return {"type": "invalid_node_type", "kind": "invalid_edge_kind"}.get(
            field, "invalid_value"
        )
    if kind == "string_pattern_mismatch":
        if "[key]" in loc:  # a map key: an attribute key or a layout ID
            return "invalid_attribute_key" if "attributes" in names else "invalid_id"
        return "invalid_id" if field in {"id", "source", "target"} else "invalid_value"
    # With a BeforeValidator in front, Pydantic reports string lengths with the
    # generic ``too_short``/``too_long`` types, the same as lists and maps.
    if kind == "too_long":
        return _too_long_code(loc)
    if kind in {"too_short", "string_too_short"}:
        return "too_short"
    if kind == "string_too_long":
        return "too_long"
    if kind == "finite_number":
        return "non_finite_number"
    if kind in _RANGE_ERRORS:
        return "out_of_range"
    if kind.endswith("_type"):  # string_type, float_type, model_type, dict_type, ...
        return "invalid_type"
    return "invalid_value"


def _validate_part[M: BaseModel](
    model: type[M], data: object, prefix: str, details: list[CanvasErrorDetail]
) -> M | None:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        details.extend(
            CanvasErrorDetail(path=_path(prefix, e["loc"]), code=_code(e)) for e in errors
        )
    except CanvasValidationError as exc:
        details.extend(
            CanvasErrorDetail(path=_join(prefix, d.path), code=d.code) for d in exc.details
        )
    return None


def _layout_issues(graph: SemanticGraphV1, layout: CanvasLayoutV1) -> list[CanvasErrorDetail]:
    node_ids = {node.id for node in graph.nodes}
    edge_ids = {edge.id for edge in graph.edges}
    # The keys passed the ID patterns, so they are safe to put in a path.
    return [
        CanvasErrorDetail(path=f"layout.nodes.{key}", code="unknown_layout_key")
        for key in layout.nodes
        if key not in node_ids
    ] + [
        CanvasErrorDetail(path=f"layout.edges.{key}", code="unknown_layout_key")
        for key in layout.edges
        if key not in edge_ids
    ]


def validate_canvas(
    semantic_graph: object, layout: object
) -> tuple[SemanticGraphV1, CanvasLayoutV1]:
    """Validate a graph and its layout together, or raise ``CanvasValidationError``.

    Paths start with ``semantic_graph`` or ``layout``, as in the D8 request
    body. Field errors of both parts are reported together; the layout key
    check runs only when both parts are valid on their own.
    """
    details: list[CanvasErrorDetail] = []
    graph = _validate_part(SemanticGraphV1, semantic_graph, "semantic_graph", details)
    canvas_layout = _validate_part(CanvasLayoutV1, layout, "layout", details)
    if graph is not None and canvas_layout is not None:
        details.extend(_layout_issues(graph, canvas_layout))
        if not details:
            return graph, canvas_layout
    # Raised outside the ``except`` blocks above, so the exception carries no
    # ``__context__``: the Pydantic error (with the input values) is gone.
    raise CanvasValidationError(details)


# -- canonical JSON (D7) -----------------------------------------------------------------


def canonical_json(value: object) -> bytes:
    """Sorted keys, no whitespace, UTF-8. NaN and infinity raise ``ValueError``."""
    text = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return text.encode("utf-8")


def content_hash(
    schema_version: int, semantic_graph: Mapping[str, Any], layout: Mapping[str, Any]
) -> str:
    """sha256 hex of the canonical JSON of ``{schema_version, semantic_graph, layout}``.

    Pass ``model.model_dump(mode="json")`` of validated models, so that equal
    content always has the same keys and number types.
    """
    envelope = {
        "schema_version": schema_version,
        "semantic_graph": semantic_graph,
        "layout": layout,
    }
    return hashlib.sha256(canonical_json(envelope)).hexdigest()
