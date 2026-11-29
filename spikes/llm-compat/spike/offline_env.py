"""The offline runtime environment from M00 decision D10.

Every variable must be set before the first ``import litellm`` (or any module
that imports it, such as ``langchain_litellm``), because LiteLLM reads them at
import time.

The verified tiktoken cache (REA-109, M01 D2 amendment to M00 D10) comes from
the app (``app.llm.offline``), so the spike and the app run the same code: the
litellm 1.111.0 Windows wheel ships its tokenizer files with CRLF line endings,
and without the cache tiktoken would try to download them.
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

from app.llm.offline import CACHE_DIR_VARIABLE, bundled_tokenizer_dir, prepare_tiktoken_cache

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


def _private_cache_dir() -> Path:
    path = Path(tempfile.mkdtemp(prefix="llm-compat-tiktoken-"))
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


def apply_offline_env(
    environ: dict[str, str] | None = None, *, tiktoken_cache_dir: Path | None = None
) -> None:
    target = os.environ if environ is None else environ
    target.update(OFFLINE_ENV)
    target.update(CHECKPOINT_ENV)
    for name in MUST_BE_UNSET:
        target.pop(name, None)
    cache_dir = tiktoken_cache_dir or _private_cache_dir()
    prepare_tiktoken_cache(bundled_tokenizer_dir(), cache_dir)  # fails closed on a bad file
    target[CACHE_DIR_VARIABLE] = str(cache_dir)


def without_offline_env(environ: dict[str, str]) -> dict[str, str]:
    """A copy of ``environ`` with every D10 variable removed (for the contrast check)."""
    removed = {*OFFLINE_ENV, *MUST_BE_UNSET, CACHE_DIR_VARIABLE}
    return {k: v for k, v in environ.items() if k not in removed}
