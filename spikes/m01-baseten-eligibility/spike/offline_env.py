"""The offline runtime environment from M00 decision D10 (copied from spikes/llm-compat).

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

# LiteLLM falls back to these when a call passes no explicit key or base URL.
# The spike always passes both explicitly, and removes these so that a stray
# shell variable can neither supply a key nor redirect a call.
BASETEN_FALLBACK_ENV: tuple[str, ...] = ("BASETEN_API_KEY", "BASETEN_API_BASE")


def apply_offline_env(environ: dict[str, str] | None = None) -> None:
    target = os.environ if environ is None else environ
    target.update(OFFLINE_ENV)
    for name in (*MUST_BE_UNSET, *BASETEN_FALLBACK_ENV):
        target.pop(name, None)
