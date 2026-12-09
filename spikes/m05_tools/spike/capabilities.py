"""LiteLLM's local-map capability facts for a target (keyless, no network).

D14 wants ``verified | unverified | unsupported`` per capability. The map value
gives all three: ``True``, ``None`` (missing) and ``False``. LiteLLM's helper
functions (``litellm.supports_*``) return a bool and report a missing value as
``False``; both are recorded so the difference stays visible.
"""

from dataclasses import dataclass
from typing import Literal

import litellm

from spike.targets import Target

type CapabilityStatus = Literal["verified", "unverified", "unsupported"]

CAPABILITIES = (
    "supports_function_calling",
    "supports_response_schema",
    "supports_parallel_function_calling",
)


@dataclass(frozen=True)
class Capability:
    map_value: bool | None
    helper: bool
    status: CapabilityStatus


def classify(value: bool | None) -> CapabilityStatus:
    if value is True:
        return "verified"
    if value is False:
        return "unsupported"
    return "unverified"


def capability_report(target: Target) -> dict[str, Capability]:
    info = litellm.get_model_info(target.litellm_model)
    report = {}
    for name in CAPABILITIES:
        raw = info.get(name)
        value = raw if isinstance(raw, bool) else None
        helper = bool(getattr(litellm, name)(model=target.litellm_model))
        report[name] = Capability(map_value=value, helper=helper, status=classify(value))
    return report
