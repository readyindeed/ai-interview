"""A Pydantic model as a strict JSON schema for structured output (M02 D9).

Providers' strict modes (OpenAI ``json_schema`` with ``strict: true``, and the
OpenAI-compatible Baseten Model API) need a closed schema: every property
listed in ``required`` (an optional value is ``null``, never a missing key) and
``additionalProperties: false`` on every object. Pydantic writes nested models
under ``$defs`` and points at them with ``$ref``; not every provider resolves
references, so they are inlined here.

The model is the contract: this function only reshapes its schema and refuses a
model that is not strict, so a field with a default can never quietly become
optional for the provider. Length and item limits (``maxLength``,
``maxItems``) stay in the schema; Pydantic enforces them again when parsing.
"""

import copy
from typing import Any

from pydantic import BaseModel


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """``model``'s JSON schema with references inlined; raises ``ValueError`` if not strict."""
    schema = model.model_json_schema()
    definitions: dict[str, Any] = schema.pop("$defs", {})
    inlined: dict[str, Any] = _inline(schema, definitions, ())
    _require_strict(inlined, model.__name__)
    return inlined


def _inline(node: Any, definitions: dict[str, Any], seen: tuple[str, ...]) -> Any:
    if isinstance(node, dict):
        reference = node.get("$ref")
        if isinstance(reference, str):
            name = reference.removeprefix("#/$defs/")
            if name in seen:
                raise ValueError(f"recursive schema {name!r} cannot be inlined")
            target = copy.deepcopy(definitions[name])
            return _inline(target, definitions, (*seen, name))
        return {key: _inline(value, definitions, seen) for key, value in node.items()}
    if isinstance(node, list):
        return [_inline(value, definitions, seen) for value in node]
    return node


def _require_strict(node: Any, name: str) -> None:
    if isinstance(node, dict):
        if node.get("type") == "object":
            properties = node.get("properties", {})
            if node.get("additionalProperties") is not False:
                raise ValueError(f"{name}: an object allows extra properties; not strict")
            if sorted(node.get("required", [])) != sorted(properties):
                raise ValueError(f"{name}: every property must be required; not strict")
        for value in node.values():
            _require_strict(value, name)
    elif isinstance(node, list):
        for value in node:
            _require_strict(value, name)
