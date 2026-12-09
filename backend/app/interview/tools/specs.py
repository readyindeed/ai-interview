"""The three tool specs and their strict argument models (M05 D3, D5, D7, D8, D9, D12).

Each argument model is the contract the provider sees and the backend enforces:

* every field is required; an optional value is ``null``, never a missing key;
* no extra fields (``additionalProperties: false``);
* strict types: ``"10"`` is not 10 and ``true`` is not 1; an integer is a valid number;
* the D7/D8/D9 bounds, sent to the model as ``minimum``/``maximum``/``pattern``.

``ToolSpec.json_schema()`` is OpenAI strict-mode compatible as it stands: the
models are flat, so there are no ``$ref`` to inline, and no field has a default.
The argument classes deliberately carry no docstring, because Pydantic would
send it as the schema ``description``: what the model reads about a tool is the
versioned prompt ``tools@1`` (D16, written in T07), never text in code.

``inspect_canvas.analyses`` must be unique. That rule is checked here and not
sent as ``uniqueItems``, which is not in OpenAI's list of strict-mode keywords.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.canvas.schemas import NodeId
from app.interview.domain.phases import Phase
from app.interview.tools.contracts import (
    MAX_ERROR_MESSAGE_CHARS,
    ConstraintId,
    ToolCallError,
    ToolErrorCode,
    ToolName,
)


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


# --- estimate_capacity (D7) ------------------------------------------------------------
#
# Plain aliases, not ``type`` statements: Pydantic writes a ``type`` alias as a
# ``$defs`` entry and a ``$ref``, and the schema must stay flat.
#
# Every input except ``daily_active_users`` may be null (approved 2026-12-09,
# REA-32): an output whose inputs are null is left out and its inputs are listed
# in ``missing_inputs`` (T03). ``replication_factor`` null means 1 and
# ``peak_to_average_ratio`` null means 2.0.

_PerUserPerDay = Annotated[float, Field(ge=0, le=1_000_000)]
_Bytes = Annotated[int, Field(ge=0, le=1_000_000_000)]


class EstimateCapacityArguments(ToolArguments):
    daily_active_users: Annotated[int, Field(ge=1, le=10_000_000_000)]
    reads_per_user_per_day: _PerUserPerDay | None
    writes_per_user_per_day: _PerUserPerDay | None
    avg_read_response_bytes: _Bytes | None
    avg_write_payload_bytes: _Bytes | None
    retention_days: Annotated[int, Field(ge=1, le=36_500)] | None
    replication_factor: Annotated[int, Field(ge=1, le=10)] | None
    peak_to_average_ratio: Annotated[float, Field(ge=1, le=20)] | None


# --- inspect_canvas (D8) ---------------------------------------------------------------

CanvasAnalysis = Literal["summary", "disconnected_nodes", "cycles", "paths", "dependencies"]


class InspectCanvasArguments(ToolArguments):
    analyses: Annotated[list[CanvasAnalysis], Field(min_length=1, max_length=5)]
    # The M04 node pattern ``^n[1-9][0-9]{0,3}$``. Whether a node exists in the
    # turn's revision is checked by the tool (T04).
    from_node_id: NodeId | None
    to_node_id: NodeId | None
    node_id: NodeId | None
    # Null means 5.
    max_paths: Annotated[int, Field(ge=1, le=10)] | None

    @model_validator(mode="after")
    def _check_analyses(self) -> Self:
        if len(set(self.analyses)) != len(self.analyses):
            raise ValueError("analyses must be unique")
        if "paths" in self.analyses:
            if self.from_node_id is None or self.to_node_id is None:
                raise ValueError("paths needs from_node_id and to_node_id")
            # Approved on 2026-12-09 (REA-56): a way back to the same node is a cycle.
            if self.from_node_id == self.to_node_id:
                raise ValueError("from_node_id and to_node_id must differ for paths")
        if "dependencies" in self.analyses and self.node_id is None:
            raise ValueError("dependencies needs node_id")
        return self


# --- add_constraint (D9) ---------------------------------------------------------------


class AddConstraintArguments(ToolArguments):
    constraint_id: ConstraintId


# --- The specs -------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    name: ToolName
    arguments: type[ToolArguments]
    allowed_phases: frozenset[Phase]
    # D12. Applied by the T07 executor with ``asyncio.timeout``.
    timeout_ms: int

    def json_schema(self) -> dict[str, Any]:
        """The argument schema sent as the tool's ``parameters`` (strict mode)."""
        return self.arguments.model_json_schema()


# D3, in this order: ``tools_for_phase`` keeps it, so the tool list sent to the
# model is stable.
TOOL_SPECS: Mapping[ToolName, ToolSpec] = MappingProxyType(
    {
        ToolName.ESTIMATE_CAPACITY: ToolSpec(
            name=ToolName.ESTIMATE_CAPACITY,
            arguments=EstimateCapacityArguments,
            allowed_phases=frozenset({Phase.CAPACITY_ESTIMATION, Phase.DEEP_DIVE}),
            timeout_ms=200,
        ),
        ToolName.INSPECT_CANVAS: ToolSpec(
            name=ToolName.INSPECT_CANVAS,
            arguments=InspectCanvasArguments,
            allowed_phases=frozenset({Phase.HIGH_LEVEL_DESIGN, Phase.DEEP_DIVE}),
            timeout_ms=500,
        ),
        ToolName.ADD_CONSTRAINT: ToolSpec(
            name=ToolName.ADD_CONSTRAINT,
            arguments=AddConstraintArguments,
            allowed_phases=frozenset({Phase.DEEP_DIVE}),
            timeout_ms=300,
        ),
    }
)

INVALID_ARGUMENTS_PREFIX = "Not executed: invalid arguments."
_MAX_REPORTED_ERRORS = 3
_MAX_LOCATION_CHARS = 64


def parse_arguments(spec: ToolSpec, arguments_raw: str) -> ToolArguments:
    """``arguments_raw`` (the provider's JSON string) as ``spec``'s argument model.

    Raises ``ToolCallError(invalid_arguments)`` for unparseable JSON, a value that
    is not an object, a missing, extra or wrongly typed field, or a value out of
    bounds. The message names the fields and rules, never the values.
    """
    try:
        return spec.arguments.model_validate_json(arguments_raw)
    except ValidationError as error:
        raise ToolCallError(ToolErrorCode.INVALID_ARGUMENTS, _describe(error)) from None


def _describe(error: ValidationError) -> str:
    details = error.errors(include_url=False, include_input=False, include_context=False)
    parts: list[str] = []
    for detail in details[:_MAX_REPORTED_ERRORS]:
        location = ".".join(str(part)[:_MAX_LOCATION_CHARS] for part in detail["loc"])
        parts.append(f"{location}: {detail['msg']}" if location else detail["msg"])
    if len(details) > _MAX_REPORTED_ERRORS:
        parts.append(f"{len(details) - _MAX_REPORTED_ERRORS} more")
    message = f"{INVALID_ARGUMENTS_PREFIX} {'; '.join(parts)}"
    if len(message) > MAX_ERROR_MESSAGE_CHARS:
        message = message[: MAX_ERROR_MESSAGE_CHARS - 3] + "..."
    return message


def duplicate_key(name: ToolName, arguments: ToolArguments) -> str:
    """The D5 duplicate key: the tool name and the parsed arguments as sorted-key JSON.

    Parsed, so ``1`` and ``1.0`` for a number field, or a different key order,
    give the same key. List order still counts.
    """
    canonical = json.dumps(
        arguments.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return f"{name}:{canonical}"
