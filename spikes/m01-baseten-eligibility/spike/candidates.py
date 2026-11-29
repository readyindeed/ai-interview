"""DeepSeek and GLM models on the Baseten Model API, as listed on 2026-11-29.

Source: https://docs.baseten.co/inference/model-apis/overview.md (model table)
and https://docs.baseten.co/inference/model-apis/deprecation.md (planned
deprecations). LiteLLM's ``*-latest`` aliases are left out on purpose: their
target changes without notice, and a session must never silently change model.

Entries that LiteLLM 1.111.0's map still carries with a past
``deprecation_date`` (2026-10-16), such as ``deepseek-ai/DeepSeek-V3.1`` or
``zai-org/GLM-4.7``, are no longer in Baseten's table and are not candidates.
"""

from dataclasses import dataclass

# 2026-12-18 at 5 PM Pacific (PST, UTC-8), as the deprecation page states it.
DEPRECATION_CUTOFF = "2026-12-18T17:00-08:00"


@dataclass(frozen=True)
class Deprecation:
    inactive_after: str
    replacement: str


@dataclass(frozen=True)
class Candidate:
    slug: str
    deprecation: Deprecation | None = None

    @property
    def litellm_model(self) -> str:
        return f"baseten/{self.slug}"


def _deprecated(slug: str, replacement: str) -> Candidate:
    return Candidate(slug, Deprecation(DEPRECATION_CUTOFF, replacement))


CANDIDATES: tuple[Candidate, ...] = (
    Candidate("deepseek-ai/DeepSeek-V4-Pro-0813"),
    _deprecated("deepseek-ai/DeepSeek-V4-Flash-0731", "deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    _deprecated("deepseek-ai/DeepSeek-V4.1-Flash", "deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    Candidate("deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    Candidate("deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast"),
    _deprecated(
        "deepseek-ai/DeepSeek-V4.1-Flash-Fast", "deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast"
    ),
    Candidate("zai-org/GLM-5.2"),
    _deprecated("zai-org/GLM-5.2-Fast", "zai-org/GLM-5.3-Fast"),
    Candidate("zai-org/GLM-5.3"),
    Candidate("zai-org/GLM-5.3-Fast"),
    Candidate("zai-org/GLM-5.3-Flash"),
)


def active_candidates() -> tuple[Candidate, ...]:
    """Candidates without a planned deprecation: the only ones worth a default."""
    return tuple(c for c in CANDIDATES if c.deprecation is None)


def find(slug: str) -> Candidate | None:
    return next((c for c in CANDIDATES if c.slug == slug), None)
