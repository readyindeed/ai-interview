"""The offline runtime environment from M00 decision D10.

Every variable must be set before the first ``import litellm`` (or any module
that imports it, such as ``langchain_litellm``), because LiteLLM reads them at
import time.
"""

import os

OFFLINE_ENV: dict[str, str] = {
    "LITELLM_OFFLINE_MODE": "true",
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    "LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS": "true",
    "LITELLM_LOCAL_AUTOROUTER_PRESETS": "true",
    "LITELLM_DISABLE_LATEST_RELEASE_CHECK": "true",
    "LANGSMITH_TRACING": "false",
    "LANGCHAIN_TRACING_V2": "false",
}

# Never set: its presence would allow LangSmith uploads.
MUST_BE_UNSET: tuple[str, ...] = ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY")

# Recommended by the langgraph-checkpoint-postgres README; tested on (REA-12).
CHECKPOINT_ENV: dict[str, str] = {"LANGGRAPH_STRICT_MSGPACK": "true"}


def apply_offline_env(environ: dict[str, str] | None = None) -> None:
    target = os.environ if environ is None else environ
    target.update(OFFLINE_ENV)
    target.update(CHECKPOINT_ENV)
    for name in MUST_BE_UNSET:
        target.pop(name, None)


def without_offline_env(environ: dict[str, str]) -> dict[str, str]:
    """A copy of ``environ`` with every D10 variable removed (for the contrast check)."""
    return {k: v for k, v in environ.items() if k not in OFFLINE_ENV and k not in MUST_BE_UNSET}
