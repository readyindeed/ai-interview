"""The stored form of ``interview_sessions.model_config`` (M07 D7, A5; REA-77).

Two shapes live in the column, told apart by ``schema_version`` inside the JSONB
(approved for REA-77 on 2026-12-12; no migration):

* **v1** (M01-M06): ``{fast, balanced, quality}``, no ``schema_version``.
  Still readable; such a session has no capability snapshot.
* **v2**: the three model IDs plus ``capability_snapshot``: per profile the model
  and the status of each capability that profile requires (D5), the warnings
  the user saw, the LiteLLM version the statuses come from and when they were
  checked. In fake mode nothing is checked: the per-profile capabilities are
  empty and ``litellm_version`` is ``None``.

The snapshot records what was known when the session started. It is never
re-read to change the models: the gateway checks capabilities again at call
time, and the models stay the session's (D7).
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.llm.capabilities import capability_label
from app.llm.contracts import Capability, CapabilityStatus, ModelConfig, Profile

MODEL_CONFIG_SCHEMA_VERSION: Literal[2] = 2

_PROFILE_NAMES: dict[Profile, str] = {"fast": "Fast", "balanced": "Balanced", "quality": "Quality"}


class _Stored(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProfileSnapshot(_Stored):
    model: str = Field(min_length=1)
    # Only the capabilities the profile requires (D5); empty when nothing was checked.
    capabilities: dict[Capability, CapabilityStatus]


class CapabilitySnapshot(_Stored):
    profiles: dict[Profile, ProfileSnapshot]
    warnings: list[str]
    litellm_version: str | None
    checked_at: datetime


class StoredModelConfig(_Stored):
    schema_version: Literal[2]
    fast: str = Field(min_length=1)
    balanced: str = Field(min_length=1)
    quality: str = Field(min_length=1)
    capability_snapshot: CapabilitySnapshot


def capability_warnings(profiles: dict[Profile, ProfileSnapshot]) -> list[str]:
    """One line per profile that runs on unverified or unknown capabilities (D5)."""
    lines: list[str] = []
    for profile, snapshot in profiles.items():
        uncertain = [
            f"{capability_label(capability)} {status}"
            for capability, status in snapshot.capabilities.items()
            if status in ("unverified", "unknown")
        ]
        if uncertain:
            lines.append(f"{_PROFILE_NAMES[profile]} ({snapshot.model}): {', '.join(uncertain)}.")
    return lines


def stored_model_config(
    models: ModelConfig,
    *,
    profiles: dict[Profile, ProfileSnapshot],
    extra_warnings: list[str],
    litellm_version: str | None,
    checked_at: datetime,
) -> dict[str, Any]:
    """The v2 JSON for a new session."""
    warnings = capability_warnings(profiles) + [w for w in dict.fromkeys(extra_warnings) if w]
    stored = StoredModelConfig(
        schema_version=MODEL_CONFIG_SCHEMA_VERSION,
        fast=models.fast,
        balanced=models.balanced,
        quality=models.quality,
        capability_snapshot=CapabilitySnapshot(
            profiles=profiles,
            warnings=warnings,
            litellm_version=litellm_version,
            checked_at=checked_at,
        ),
    )
    return stored.model_dump(mode="json")


def parse_model_config(raw: Any) -> tuple[ModelConfig, CapabilitySnapshot | None]:
    """The models and, for a v2 row, the snapshot. Raises ``ValidationError``."""
    if isinstance(raw, dict) and "schema_version" in raw:
        stored = StoredModelConfig.model_validate(raw)
        models = ModelConfig(fast=stored.fast, balanced=stored.balanced, quality=stored.quality)
        return models, stored.capability_snapshot
    return ModelConfig.model_validate(raw), None
