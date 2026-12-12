"""Capability records: Git-versioned YAML, one file per provider (M07 D4, A1).

A record says what is known about one capability of one model, and where that
knowledge comes from. The files sit next to this module
(``backend/app/llm/capabilities/<provider>.yaml``); there is no database table.

**How a model's capabilities are resolved** (``resolve_capabilities``), per
capability:

1. A record for the model and capability wins. A ``verified`` record made on
   another LiteLLM version than the installed one is shown as ``unverified``
   with the warning "verified on LiteLLM <version>".
2. Otherwise LiteLLM's bundled model map is read with the A1 table
   (``litellm_reading``): "yes" is ``unverified``, "no" is ``unknown`` with a
   warning (the map is not authoritative), nothing is ``unknown``.

Only a record can say ``known_incompatible`` (a provider API reported the
capability missing) or ``verified`` (a smoke run showed it). LiteLLM's map never
gives either.

The map entry arrives here as a plain mapping (``litellm.get_model_info``'s
result, or ``None`` for a model the map does not know), so this module never
imports LiteLLM and its rules are tested without it.
"""

import functools
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.llm.contracts import CAPABILITY_NAMES, Capability, CapabilityStatus, ModelCapabilities

CAPABILITIES_DIR = Path(__file__).resolve().parent
# The providers that may have a file. M07a adds anthropic and gemini (REA-61, REA-69).
RECORD_PROVIDERS = frozenset({"openai", "baseten"})

# D4 sources. ``experiment`` (approved for REA-77 on 2026-12-12): a recorded,
# approved paid run outside the T10 smoke protocol, such as the M01 spike or an
# M02-M05 experiment. It can say ``unverified``, never ``verified``.
type CapabilitySource = Literal[
    "smoke_test", "contract_test", "provider_api", "litellm_metadata", "experiment"
]

CAPABILITIES: tuple[Capability, ...] = CAPABILITY_NAMES

# The A1 table: the map flag behind each capability it can speak about.
_MAP_FLAGS: dict[Capability, str] = {
    "structured_output": "supports_response_schema",
    "tool_calling": "supports_function_calling",
    "parallel_tool_calls": "supports_parallel_function_calling",
    "streaming": "supports_native_streaming",
}
_LABELS: dict[Capability, str] = {
    "structured_output": "structured output",
    "tool_calling": "tool calling",
    "tools_with_structured_output": "tools with structured output",
    "streaming": "streaming",
    "streaming_usage": "usage in the stream",
    "cost_known": "known prices",
    "parallel_tool_calls": "the parallel tool-call flag",
}


def capability_label(capability: Capability) -> str:
    """A short human name for a capability, for warning texts."""
    return _LABELS[capability]


class CapabilityFileError(ValueError):
    """A capability file is invalid: the app does not start (D4)."""


class CapabilityRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    model_id: str = Field(min_length=1)
    litellm_model: str = Field(min_length=1)
    capability: Capability
    status: CapabilityStatus
    source: CapabilitySource
    # A repository path to the evidence, such as an experiment report.
    evidence_ref: str = Field(min_length=1)
    litellm_version: str = Field(min_length=1)
    app_version: str = Field(min_length=1)
    checked_at: date

    @model_validator(mode="after")
    def _only_a_smoke_test_verifies(self) -> Self:
        if self.status == "verified" and self.source != "smoke_test":
            raise ValueError("only smoke_test evidence can set verified")
        return self


class CapabilityFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1]
    records: list[CapabilityRecord]


class CapabilityRegistry:
    """Every record of every provider file, looked up by (provider, model, capability)."""

    def __init__(self, records: Mapping[str, list[CapabilityRecord]]) -> None:
        self._by_provider = {p: list(rs) for p, rs in records.items()}
        self._index: dict[tuple[str, str, Capability], CapabilityRecord] = {
            (r.provider, r.model_id, r.capability): r for rs in records.values() for r in rs
        }

    def providers(self) -> list[str]:
        return sorted(self._by_provider)

    def all_records(self) -> list[CapabilityRecord]:
        return [r for p in self.providers() for r in self._by_provider[p]]

    def record(self, provider: str, model: str, capability: Capability) -> CapabilityRecord | None:
        return self._index.get((provider, model, capability))


def _load_file(path: Path) -> list[CapabilityRecord]:
    provider = path.stem
    if provider not in RECORD_PROVIDERS:
        raise CapabilityFileError(f"{path.name}: {provider!r} is not a supported provider")
    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        raise CapabilityFileError(f"{path.name}: invalid YAML") from None
    try:
        parsed = CapabilityFile.model_validate(raw)
    except ValidationError as exc:
        # Field locations and messages only: the files are ours, but keep it short.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}" for error in exc.errors()
        )
        raise CapabilityFileError(f"{path.name}: {problems}") from None
    seen: set[tuple[str, Capability]] = set()
    for record in parsed.records:
        if record.provider != provider:
            raise CapabilityFileError(
                f"{path.name}: a record names provider {record.provider!r}, not {provider!r}"
            )
        key = (record.model_id, record.capability)
        if key in seen:
            raise CapabilityFileError(
                f"{path.name}: duplicate record for {record.model_id} {record.capability}"
            )
        seen.add(key)
    return parsed.records


def load_capability_registry(directory: Path = CAPABILITIES_DIR) -> CapabilityRegistry:
    """Reads every ``*.yaml`` in ``directory``. Raises ``CapabilityFileError`` naming the file."""
    return CapabilityRegistry(
        {path.stem: _load_file(path) for path in sorted(directory.glob("*.yaml"))}
    )


@functools.cache
def default_capability_registry() -> CapabilityRegistry:
    """The app's own records, read once. The lifespan reads them at startup, so an
    invalid file stops the app before the first call needs them."""
    return load_capability_registry(CAPABILITIES_DIR)


def litellm_reading(
    info: Mapping[str, Any] | None, capability: Capability
) -> tuple[CapabilityStatus, str | None]:
    """One capability from LiteLLM's map entry, by the A1 table; ``(status, warning)``.

    ``info`` is ``None`` for a model the map does not know. LiteLLM's own
    ``supports_*`` helpers return ``False`` for a missing value, which would turn
    "nothing" into "no" (REA-40), so the entry is read directly.
    """
    if info is None:
        return "unknown", None
    if capability == "cost_known":
        prices = (info.get("input_cost_per_token"), info.get("output_cost_per_token"))
        known = all(isinstance(p, int | float) and not isinstance(p, bool) for p in prices)
        return ("unverified" if known else "unknown"), None
    flag = _MAP_FLAGS.get(capability)
    if flag is None:
        return "unknown", None
    value = info.get(flag)
    if value is True:
        return "unverified", None
    if value is False:
        return "unknown", (
            f"LiteLLM's model map says {capability_label(capability)} is not supported; "
            "the map is not authoritative, so it is treated as unknown."
        )
    return "unknown", None


def resolve_capabilities(
    provider: str,
    model: str,
    info: Mapping[str, Any] | None,
    registry: CapabilityRegistry,
    *,
    litellm_version: str | None,
) -> ModelCapabilities:
    """The model's status per capability: its records first, then the map (D4, A1)."""
    statuses: dict[str, CapabilityStatus] = {}
    warnings: list[str] = []
    for capability in CAPABILITIES:
        record = registry.record(provider, model, capability)
        if record is not None:
            status = record.status
            if status == "verified" and record.litellm_version != litellm_version:
                status = "unverified"
                warnings.append(
                    f"{capability_label(capability).capitalize()} was verified on LiteLLM "
                    f"{record.litellm_version}, not on the installed version."
                )
            statuses[capability] = status
            continue
        status, warning = litellm_reading(info, capability)
        statuses[capability] = status
        if warning is not None:
            warnings.append(warning)
    return ModelCapabilities.model_validate({**statuses, "warnings": tuple(warnings)})
