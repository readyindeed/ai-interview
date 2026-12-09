"""The M05 decision call as the spike sends it, and how D4 reads the response.

**The call** (``decision_call_kwargs``) follows the app's M02 structured call
(``app.llm.adapters.litellm_common.complete_structured``) and adds the D4 tool
arguments:

* non-streamed, ``max_tokens`` = the app's decision limit (1024);
* ``response_format`` = the app's strict ``InterviewDecision`` schema, built by
  the app's own ``strict_json_schema``;
* ``num_retries=0`` and ``max_retries=0``; for ``baseten/`` also
  ``allowed_openai_params=["max_retries"]`` (REA-39 L1);
* with tools: ``tools=[estimate_capacity]``, ``tool_choice`` (``auto`` unless a
  probe forces the function) and ``parallel_tool_calls=False``. For ``baseten/``
  LiteLLM refuses ``parallel_tool_calls`` unless it is in
  ``allowed_openai_params`` (L4), so it is added there. That sends the flag to
  Baseten although ``litellm.supports_parallel_function_calling`` says ``False``
  (the map has no value): decided for this spike only, the D4 reading is an open
  question for T06.
* ``reasoning_effort``: whatever the app sends for the ``decision`` task. In
  this checkout that is nothing for both providers, so the provider default
  applies (Baseten: reasoning on).

**The reading** (``summarize``) applies D4: a response with tool calls is a tool
step and its content is discarded; otherwise the content must parse as an
``InterviewDecision``, or the step is invalid. Nothing is repaired.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import litellm
from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.interview.domain.decision import InterviewDecision
from app.llm.adapters.baseten import REASONING_EFFORT
from app.llm.adapters.litellm_common import _hidden_model, _reported_usage
from app.llm.contracts import Usage
from app.llm.structured import strict_json_schema
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from spike.targets import Target

DECISION_MAX_OUTPUT_TOKENS = TASK_MAX_OUTPUT_TOKENS["decision"]
# The name the app's gateway gives the schema (``gateway.py``: ``schema.__name__``).
DECISION_SCHEMA_NAME = InterviewDecision.__name__
RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": DECISION_SCHEMA_NAME,
        "schema": strict_json_schema(InterviewDecision),
        "strict": True,
    },
}
DECISION_REASONING_EFFORT: dict[str, str | None] = {
    "openai": None,  # D11: OpenAI calls never send reasoning_effort
    "baseten": REASONING_EFFORT.get("decision"),
}

# D7's arguments, in OpenAI strict mode: every field required, the optional ones
# nullable, no extra properties. The description is a placeholder: tool
# descriptions are versioned prompts (``tools@1``) and belong to T03-T07.
ESTIMATE_CAPACITY_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "estimate_capacity",
        "description": (
            "Deterministic capacity arithmetic: average and peak QPS, storage and "
            "bandwidth from the candidate's numbers. Read-only."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "daily_active_users": {"type": "integer", "minimum": 1, "maximum": 10_000_000_000},
                "reads_per_user_per_day": {"type": "number", "minimum": 0, "maximum": 1_000_000},
                "writes_per_user_per_day": {"type": "number", "minimum": 0, "maximum": 1_000_000},
                "avg_read_response_bytes": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 1_000_000_000,
                },
                "avg_write_payload_bytes": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 1_000_000_000,
                },
                "retention_days": {"type": "integer", "minimum": 1, "maximum": 36_500},
                "replication_factor": {"type": ["integer", "null"], "minimum": 1, "maximum": 10},
                "peak_to_average_ratio": {"type": ["number", "null"], "minimum": 1, "maximum": 20},
            },
            "required": [
                "daily_active_users",
                "reads_per_user_per_day",
                "writes_per_user_per_day",
                "avg_read_response_bytes",
                "avg_write_payload_bytes",
                "retention_days",
                "replication_factor",
                "peak_to_average_ratio",
            ],
            "additionalProperties": False,
        },
    },
}


class EstimateCapacityArgs(BaseModel):
    """D7's bounds, to tell whether a model's arguments would pass validation."""

    model_config = ConfigDict(extra="forbid", strict=True)

    daily_active_users: int = Field(ge=1, le=10_000_000_000)
    reads_per_user_per_day: float = Field(ge=0, le=1_000_000)
    writes_per_user_per_day: float = Field(ge=0, le=1_000_000)
    avg_read_response_bytes: int = Field(ge=0, le=1_000_000_000)
    avg_write_payload_bytes: int = Field(ge=0, le=1_000_000_000)
    retention_days: int = Field(ge=1, le=36_500)
    replication_factor: int | None = Field(ge=1, le=10)
    peak_to_average_ratio: float | None = Field(ge=1, le=20)


# A D5-shaped success result for the finalization probe. Static, synthetic
# numbers: the spike has no tool implementation, and the probe only asks
# whether the model returns a valid decision after a tool result.
SYNTHETIC_TOOL_RESULT = json.dumps(
    {
        "ok": True,
        "result": {
            "avg_read_qps": {
                "value": 11570,
                "unit": "requests/s",
                "formula": "daily_active_users * reads_per_user_per_day / 86400",
            },
            "total_storage_bytes": {
                "value": 2.738e11,
                "unit": "bytes",
                "formula": "storage_bytes_per_day * retention_days * replication_factor",
            },
            "missing_inputs": [],
        },
    },
    separators=(",", ":"),
)


def decision_call_kwargs(
    target: Target,
    messages: list[dict[str, Any]],
    *,
    api_key: str,
    api_base: str,
    tools: bool,
    tool_choice: str | dict[str, Any] = "auto",
) -> dict[str, Any]:
    """The ``litellm.acompletion`` arguments of one decision call."""
    kwargs: dict[str, Any] = {
        "model": target.litellm_model,
        "messages": messages,
        "api_key": api_key,
        "api_base": api_base,
        "max_tokens": DECISION_MAX_OUTPUT_TOKENS,
        "stream": False,
        "response_format": RESPONSE_FORMAT,
        "num_retries": 0,
        "max_retries": 0,
    }
    allowed: list[str] = []
    if target.provider == "baseten":
        allowed.append("max_retries")
    if tools:
        kwargs["tools"] = [ESTIMATE_CAPACITY_TOOL]
        kwargs["tool_choice"] = tool_choice
        kwargs["parallel_tool_calls"] = False
        if target.provider == "baseten":
            allowed.append("parallel_tool_calls")
    if allowed:
        kwargs["allowed_openai_params"] = allowed
    effort = DECISION_REASONING_EFFORT[target.provider]
    if effort is not None:
        kwargs["reasoning_effort"] = effort
    return kwargs


async def run_call(kwargs: Mapping[str, Any]) -> Any:
    return await litellm.acompletion(**kwargs)


def finalization_messages(
    messages: list[dict[str, Any]], call: Mapping[str, str]
) -> list[dict[str, Any]]:
    """D13's input: the conversation, the model's tool call and its result.

    The trusted ``finalize.v1.md`` note is not part of this spike (prompt wording
    belongs to T07); the probe only asks whether a tool-less call after tool
    messages returns a valid decision.
    """
    assistant = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments_raw"]},
            }
        ],
    }
    result = {"role": "tool", "tool_call_id": call["id"], "content": SYNTHETIC_TOOL_RESULT}
    return [*messages, assistant, result]


@dataclass(frozen=True)
class ToolCall:
    id: str | None
    name: str | None
    arguments_raw: str | None
    # The Python type LiteLLM handed over (``str`` expected).
    arguments_type: str
    arguments_json_ok: bool
    # Passes D7's bounds (only meaningful for ``estimate_capacity``).
    arguments_valid: bool


type StepKind = Literal["tool_calls", "decision", "invalid"]


@dataclass(frozen=True)
class Step:
    kind: StepKind
    finish_reason: str | None
    tool_calls: tuple[ToolCall, ...]
    content_chars: int
    # D4: content next to tool calls is discarded.
    content_discarded: bool
    # ``None`` when the content was not evaluated (a tool step).
    decision_valid: bool | None
    decision_intent: str | None
    decision_action: str | None
    usage: Usage | None
    model_reported: str | None
    reasoning_chars: int


def _get(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _tool_call(raw: Any) -> ToolCall:
    function = _get(raw, "function")
    arguments = _get(function, "arguments")
    json_ok = False
    valid = False
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
            json_ok = True
        except ValueError:
            parsed = None
        if json_ok:
            try:
                EstimateCapacityArgs.model_validate(parsed)
                valid = True
            except ValidationError:
                valid = False
    return ToolCall(
        id=_get(raw, "id"),
        name=_get(function, "name"),
        arguments_raw=arguments if isinstance(arguments, str) else None,
        arguments_type=type(arguments).__name__,
        arguments_json_ok=json_ok,
        arguments_valid=valid,
    )


def summarize(response: Any) -> Step:
    choices = _get(response, "choices") or []
    choice = choices[0] if choices else None
    message = _get(choice, "message")
    content = _get(message, "content")
    content_text = content if isinstance(content, str) else ""
    reasoning = _get(message, "reasoning_content")
    calls = tuple(_tool_call(raw) for raw in (_get(message, "tool_calls") or []))
    valid: bool | None = None
    intent = action = None
    if calls:
        kind: StepKind = "tool_calls"
    else:
        try:
            decision = InterviewDecision.model_validate_json(content_text)
            valid, intent, action = True, decision.intent, decision.proposed_action
            kind = "decision"
        except ValidationError:
            valid, kind = False, "invalid"
    return Step(
        kind=kind,
        finish_reason=_get(choice, "finish_reason"),
        tool_calls=calls,
        content_chars=len(content_text),
        content_discarded=bool(calls) and bool(content_text.strip()),
        decision_valid=valid,
        decision_intent=intent,
        decision_action=action,
        usage=_reported_usage(_get(response, "usage")),
        model_reported=_hidden_model(response),
        reasoning_chars=len(reasoning) if isinstance(reasoning, str) else 0,
    )
