"""The models the spike measures (REA-36).

``DEFAULT_TARGETS`` are the app's default model of each M01 provider
(``app.config``): the keyed run measures these two only. ``ALL_TARGETS`` adds,
for the keyless model-map facts only, every Baseten Model API candidate of the
M01 eligibility spike (``spikes/m01-baseten-eligibility/spike/candidates.py``,
copied here because spikes never import each other). One model per provider is
the default; the profiles all use it (M01 D11).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    provider: str
    model: str


DEFAULT_TARGETS: tuple[Target, ...] = (
    Target("openai", "gpt-5.4-mini"),
    Target("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017"),
)

# DeepSeek and GLM models on the Baseten Model API, as listed on 2026-11-29.
BASETEN_CANDIDATES: tuple[str, ...] = (
    "deepseek-ai/DeepSeek-V4-Pro-0813",
    "deepseek-ai/DeepSeek-V4-Flash-0731",
    "deepseek-ai/DeepSeek-V4.1-Flash",
    "deepseek-ai/DeepSeek-V4.1-Flash-1017",
    "deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast",
    "deepseek-ai/DeepSeek-V4.1-Flash-Fast",
    "zai-org/GLM-5.2",
    "zai-org/GLM-5.2-Fast",
    "zai-org/GLM-5.3",
    "zai-org/GLM-5.3-Fast",
    "zai-org/GLM-5.3-Flash",
)

ALL_TARGETS: tuple[Target, ...] = (
    *DEFAULT_TARGETS,
    *(
        Target("baseten", model)
        for model in BASETEN_CANDIDATES
        if Target("baseten", model) not in DEFAULT_TARGETS
    ),
)
