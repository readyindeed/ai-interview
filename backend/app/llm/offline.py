"""The LiteLLM offline environment (M00 D10), applied before the first ``import litellm``.

Two parts:

* **Variables.** LiteLLM reads its offline switches at import time: the local
  model cost map instead of a download from GitHub, no release check, no remote
  presets. LangSmith tracing is off and its API keys are removed.
  ``LITELLM_MODE=PRODUCTION`` (REA-112, D10 amendment of 2026-12-02) stops the
  ``dotenv.load_dotenv()`` that ``import litellm`` otherwise runs: on a host run
  it finds the repository's ``.env`` and copies every entry into the process
  environment, bringing back ``LANGSMITH_API_KEY`` and proxy settings. In
  litellm 1.111.0 that load is the only thing the variable changes outside the
  proxy server.
* **A verified tiktoken cache** (REA-109, D10 amendment of 2026-11-29). LiteLLM
  points tiktoken at encoding files bundled in its wheel. The litellm 1.111.0
  Windows wheel ships them with CRLF line endings, so their sha256 does not
  match and tiktoken deletes them and downloads the originals. Here each bundled
  file is copied into a private temporary directory, with CRLF turned into LF,
  and checked against the hash tiktoken expects. A file that still does not
  match stops startup with ``TokenizerDataError``: there is no download
  fallback. ``CUSTOM_TIKTOKEN_CACHE_DIR`` makes LiteLLM use that directory.

The bundled files are never modified. The directory is created with
``tempfile.mkdtemp`` (readable by the current user only) and removed at exit.
"""

import atexit
import hashlib
import importlib.util
import os
import shutil
import tempfile
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path

OFFLINE_ENV: dict[str, str] = {
    "LITELLM_OFFLINE_MODE": "true",
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    "LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS": "true",
    "LITELLM_LOCAL_AUTOROUTER_PRESETS": "true",
    "LITELLM_DISABLE_LATEST_RELEASE_CHECK": "true",
    "LANGSMITH_TRACING": "false",
    "LANGCHAIN_TRACING_V2": "false",
    "LITELLM_MODE": "PRODUCTION",
    # Not LiteLLM's, but read the same way, when LangGraph is imported (REA-28 spike,
    # REA-64): a checkpoint restores only the types the report state names.
    "LANGGRAPH_STRICT_MSGPACK": "true",
}

# Never set: their presence would allow LangSmith uploads.
MUST_BE_UNSET: tuple[str, ...] = ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY")

CACHE_DIR_VARIABLE = "CUSTOM_TIKTOKEN_CACHE_DIR"


class TokenizerDataError(RuntimeError):
    """A bundled tokenizer file is missing or does not match tiktoken's hash."""


@dataclass(frozen=True)
class TokenizerFile:
    url: str
    sha256: str

    @property
    def cache_key(self) -> str:
        """The file name tiktoken looks for: the sha1 of the URL (not a security hash)."""
        return hashlib.sha1(self.url.encode()).hexdigest()  # noqa: S324


# The encodings litellm 1.111.0 bundles, with the hashes tiktoken 0.14.0 expects
# (tiktoken_ext/openai_public.py; tests/unit/test_llm_offline.py compares them).
_BASE = "https://openaipublic.blob.core.windows.net/encodings"
TOKENIZER_FILES: dict[str, TokenizerFile] = {
    "p50k_base": TokenizerFile(
        f"{_BASE}/p50k_base.tiktoken",
        "94b5ca7dff4d00767bc256fdd1b27e5b17361d7b8a5f968547f9f23eb70d2069",
    ),
    "cl100k_base": TokenizerFile(
        f"{_BASE}/cl100k_base.tiktoken",
        "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    ),
    "o200k_base": TokenizerFile(
        f"{_BASE}/o200k_base.tiktoken",
        "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    ),
}


def bundled_tokenizer_dir() -> Path:
    """litellm's bundled tokenizer directory, found without importing litellm."""
    spec = importlib.util.find_spec("litellm")
    if spec is None or not spec.submodule_search_locations:
        raise TokenizerDataError("litellm is not installed")
    return Path(spec.submodule_search_locations[0]) / "litellm_core_utils" / "tokenizers"


def _verified(data: bytes, expected: str) -> bytes | None:
    if hashlib.sha256(data).hexdigest() == expected:
        return data
    converted = data.replace(b"\r\n", b"\n")
    if hashlib.sha256(converted).hexdigest() == expected:
        return converted
    return None


def prepare_tiktoken_cache(
    source: Path, target: Path, files: Mapping[str, TokenizerFile] = TOKENIZER_FILES
) -> Path:
    """Copies each file from ``source`` to ``target``, verified. Returns ``target``."""
    target.mkdir(parents=True, exist_ok=True)
    for name, entry in files.items():
        path = source / entry.cache_key
        try:
            data = path.read_bytes()
        except OSError as error:
            raise TokenizerDataError(f"bundled tokenizer {name} is missing: {path}") from error
        verified = _verified(data, entry.sha256)
        if verified is None:
            raise TokenizerDataError(
                f"bundled tokenizer {name} does not match the hash tiktoken expects, "
                "even with LF line endings; refusing to let tiktoken download it"
            )
        (target / entry.cache_key).write_bytes(verified)
    return target


def configure_offline_env(
    environ: MutableMapping[str, str] | None = None, *, cache_dir: Path | None = None
) -> None:
    """Applies D10 to ``environ`` (the process environment by default).

    Without ``cache_dir`` a private temporary directory is created and removed
    when the process exits.
    """
    target_env = os.environ if environ is None else environ
    target_env.update(OFFLINE_ENV)
    for name in MUST_BE_UNSET:
        target_env.pop(name, None)
    if cache_dir is None:
        cache_dir = Path(tempfile.mkdtemp(prefix="ai-interview-tiktoken-"))
        atexit.register(shutil.rmtree, cache_dir, ignore_errors=True)
    prepare_tiktoken_cache(bundled_tokenizer_dir(), cache_dir)
    target_env[CACHE_DIR_VARIABLE] = str(cache_dir)


_process_cache_dir: Path | None = None


def ensure_offline_env() -> Path:
    """Applies D10 to the process environment once; later calls change nothing.

    Two places need it before their library loads: the LiteLLM adapter module
    (before ``import litellm``) and the M02 workflow (before LangChain and
    LangGraph, REA-19). Both call this, so the process has one tokenizer cache.
    Returns the cache directory.
    """
    global _process_cache_dir
    if _process_cache_dir is None:
        cache_dir = Path(tempfile.mkdtemp(prefix="ai-interview-tiktoken-"))
        atexit.register(shutil.rmtree, cache_dir, ignore_errors=True)
        configure_offline_env(cache_dir=cache_dir)
        _process_cache_dir = cache_dir
    return _process_cache_dir
