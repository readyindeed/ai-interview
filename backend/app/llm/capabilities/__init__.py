"""Capability records and eligibility (M07 D4, D5, A1). See ``records`` and ``eligibility``."""

from app.llm.capabilities.eligibility import (
    Eligibility,
    EligibilityResult,
    check_eligibility,
    required_for_profile,
    required_for_task,
)
from app.llm.capabilities.records import (
    CAPABILITIES,
    CAPABILITIES_DIR,
    CapabilityFileError,
    CapabilityRecord,
    CapabilityRegistry,
    CapabilitySource,
    capability_label,
    default_capability_registry,
    litellm_reading,
    load_capability_registry,
    resolve_capabilities,
)

__all__ = [
    "CAPABILITIES",
    "CAPABILITIES_DIR",
    "CapabilityFileError",
    "CapabilityRecord",
    "CapabilityRegistry",
    "CapabilitySource",
    "Eligibility",
    "EligibilityResult",
    "capability_label",
    "check_eligibility",
    "default_capability_registry",
    "litellm_reading",
    "load_capability_registry",
    "required_for_profile",
    "required_for_task",
    "resolve_capabilities",
]
