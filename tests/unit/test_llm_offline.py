"""The LiteLLM offline environment (M00 D10) and the verified tiktoken cache (REA-109).

The cache tests build a fake bundled-tokenizer directory, so they do not depend
on the platform's wheel. One test uses the real bundled files of the installed
litellm: on Windows that wheel ships them with CRLF line endings (REA-109).
"""

import hashlib
import importlib.util
import os
import re
from pathlib import Path

import pytest
from tiktoken.load import load_tiktoken_bpe

from app.llm.offline import (
    MUST_BE_UNSET,
    OFFLINE_ENV,
    TOKENIZER_FILES,
    TokenizerDataError,
    TokenizerFile,
    bundled_tokenizer_dir,
    configure_offline_env,
    ensure_offline_env,
    prepare_tiktoken_cache,
)

LF_DATA = b"IQ== 0\nIg== 1\nIw== 2\n"
CRLF_DATA = LF_DATA.replace(b"\n", b"\r\n")
URL = "https://openaipublic.blob.core.windows.net/encodings/test_base.tiktoken"
KEY = hashlib.sha1(URL.encode()).hexdigest()  # noqa: S324  # tiktoken's cache file name


def _table(data: bytes = LF_DATA) -> dict[str, TokenizerFile]:
    return {"test_base": TokenizerFile(url=URL, sha256=hashlib.sha256(data).hexdigest())}


def _bundle(tmp_path: Path, data: bytes) -> Path:
    source = tmp_path / "bundled"
    source.mkdir()
    (source / KEY).write_bytes(data)
    return source


def test_lf_file_is_copied_unchanged(tmp_path: Path) -> None:
    cache = prepare_tiktoken_cache(_bundle(tmp_path, LF_DATA), tmp_path / "cache", _table())
    assert (cache / KEY).read_bytes() == LF_DATA


def test_crlf_file_is_converted_and_verified(tmp_path: Path) -> None:
    cache = prepare_tiktoken_cache(_bundle(tmp_path, CRLF_DATA), tmp_path / "cache", _table())
    assert (cache / KEY).read_bytes() == LF_DATA


def test_the_bundled_source_is_never_modified(tmp_path: Path) -> None:
    source = _bundle(tmp_path, CRLF_DATA)
    prepare_tiktoken_cache(source, tmp_path / "cache", _table())
    assert (source / KEY).read_bytes() == CRLF_DATA


def test_a_file_that_still_mismatches_fails_closed(tmp_path: Path) -> None:
    source = _bundle(tmp_path, b"something else\r\n")
    with pytest.raises(TokenizerDataError, match="test_base"):
        prepare_tiktoken_cache(source, tmp_path / "cache", _table())
    assert not (tmp_path / "cache" / KEY).exists(), "nothing unverified may reach the cache"


def test_a_missing_bundled_file_fails_closed(tmp_path: Path) -> None:
    source = tmp_path / "empty"
    source.mkdir()
    with pytest.raises(TokenizerDataError, match="test_base"):
        prepare_tiktoken_cache(source, tmp_path / "cache", _table())


def test_tiktoken_reads_the_cache_without_a_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The no_outbound guard (autouse) fails the test if tiktoken tries to download.
    cache = prepare_tiktoken_cache(_bundle(tmp_path, CRLF_DATA), tmp_path / "cache", _table())
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(cache))
    ranks = load_tiktoken_bpe(URL, expected_hash=_table()["test_base"].sha256)
    assert ranks == {b"!": 0, b'"': 1, b"#": 2}


def test_the_real_bundled_tokenizers_verify_on_this_system(tmp_path: Path) -> None:
    """REA-109 regression: on Windows these files are CRLF in the wheel."""
    cache = prepare_tiktoken_cache(bundled_tokenizer_dir(), tmp_path / "cache")
    for name, entry in TOKENIZER_FILES.items():
        data = (cache / entry.cache_key).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry.sha256, name


def test_the_table_matches_tiktoken() -> None:
    spec = importlib.util.find_spec("tiktoken_ext.openai_public")
    assert spec is not None and spec.origin is not None
    source = Path(spec.origin).read_text(encoding="utf-8")
    known = dict(
        re.findall(r'"(https://[^"]+\.tiktoken)",\s*expected_hash="([0-9a-f]{64})"', source)
    )
    for name, entry in TOKENIZER_FILES.items():
        assert known.get(entry.url) == entry.sha256, name


def test_configure_sets_the_offline_variables_and_the_cache(tmp_path: Path) -> None:
    environ = {"LANGSMITH_API_KEY": "x", "CUSTOM_TIKTOKEN_CACHE_DIR": "/somewhere/else"}
    configure_offline_env(environ, cache_dir=tmp_path / "cache")
    for name, value in OFFLINE_ENV.items():
        assert environ[name] == value
    for name in MUST_BE_UNSET:
        assert name not in environ
    assert environ["CUSTOM_TIKTOKEN_CACHE_DIR"] == str(tmp_path / "cache")
    assert sorted(p.name for p in (tmp_path / "cache").iterdir()) == sorted(
        e.cache_key for e in TOKENIZER_FILES.values()
    )


def test_configure_turns_off_litellms_dotenv_load_even_if_dev_was_set(tmp_path: Path) -> None:
    """REA-112: any ``LITELLM_MODE`` other than ``DEV`` stops ``load_dotenv()`` at import."""
    environ = {"LITELLM_MODE": "DEV"}
    configure_offline_env(environ, cache_dir=tmp_path / "cache")
    assert environ["LITELLM_MODE"] == "PRODUCTION"


def test_the_process_environment_is_configured_once_litellm_is_loaded() -> None:
    """Importing the LiteLLM adapter module configures the real environment first."""
    import app.llm.adapters.litellm_common  # noqa: F401

    for name, value in OFFLINE_ENV.items():
        assert os.environ[name] == value
    assert Path(os.environ["CUSTOM_TIKTOKEN_CACHE_DIR"]).is_dir()


def test_ensure_offline_env_configures_the_process_once() -> None:
    """REA-19: the workflow and the LiteLLM adapter both ask for D10; one cache dir."""
    first = ensure_offline_env()
    second = ensure_offline_env()
    assert first == second == Path(os.environ["CUSTOM_TIKTOKEN_CACHE_DIR"])
    for name, value in OFFLINE_ENV.items():
        assert os.environ[name] == value
