"""Required capabilities and eligibility (M07 D5, A1, A2).

One function, ``check_eligibility``, decides whether a model may be used for a
set of required capabilities. Discovery, session creation, the report request
and the gateway's call-time check all use it, so they cannot disagree.

* ``incompatible``: a required capability is ``known_incompatible``. Refused
  with ``model_capability_missing`` (A2); the model is never switched.
* ``eligible_with_warnings``: a required capability is ``unverified`` or
  ``unknown``. Allowed, with a visible warning.
* ``eligible``: every required capability is ``verified``.

Optional capabilities (``parallel_tool_calls``, ``streaming_usage``,
``cost_known``) are never required: missing usage or prices are recorded as
unknown, and the parallel flag is simply not sent.
"""

from dataclasses import dataclass
from typing import Literal

from app.llm.contracts import Capability, ModelCapabilities, Profile, Task

type Eligibility = Literal["eligible", "eligible_with_warnings", "incompatible"]

_STRUCTURED: tuple[Capability, ...] = ("structured_output",)
_DECISION_WITH_TOOLS: tuple[Capability, ...] = (
    "tool_calling",
    "structured_output",
    "tools_with_structured_output",
)
_STREAMING: tuple[Capability, ...] = ("streaming",)

# D5, per profile: Fast makes decisions (with tools in some phases) and
# summaries, Balanced streams the response, Quality writes reports.
_BY_PROFILE: dict[Profile, tuple[Capability, ...]] = {
    "fast": _DECISION_WITH_TOOLS,
    "balanced": _STREAMING,
    "quality": _STRUCTURED,
}


def required_for_task(task: Task, *, tools: bool) -> tuple[Capability, ...]:
    """What one call of ``task`` needs (D5). ``tools``: a decision step offers tools."""
    if task in ("response", "baseline_response"):
        return _STREAMING
    if task == "decision" and tools:
        return _DECISION_WITH_TOOLS
    # decision without tools, summary, judge and every report call are structured.
    return _STRUCTURED


def required_for_profile(profile: Profile) -> tuple[Capability, ...]:
    """What every call a profile's model may get needs, together (D5)."""
    return _BY_PROFILE[profile]


@dataclass(frozen=True)
class EligibilityResult:
    verdict: Eligibility
    # Required capabilities that are known_incompatible, and those only unverified or unknown.
    incompatible: tuple[Capability, ...] = ()
    uncertain: tuple[Capability, ...] = ()


def check_eligibility(
    capabilities: ModelCapabilities, required: tuple[Capability, ...]
) -> EligibilityResult:
    incompatible = tuple(c for c in required if capabilities.status(c) == "known_incompatible")
    uncertain = tuple(c for c in required if capabilities.status(c) in ("unverified", "unknown"))
    if incompatible:
        return EligibilityResult("incompatible", incompatible, uncertain)
    if uncertain:
        return EligibilityResult("eligible_with_warnings", (), uncertain)
    return EligibilityResult("eligible")
