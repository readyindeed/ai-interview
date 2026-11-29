"""The spike's offline environment includes the verified tiktoken cache (REA-109)."""

import os
from pathlib import Path

import litellm
from app.llm.offline import CACHE_DIR_VARIABLE, TOKENIZER_FILES

from spike.offline_env import OFFLINE_ENV, apply_offline_env, without_offline_env


def test_the_session_points_tiktoken_at_a_verified_cache() -> None:
    cache = Path(os.environ[CACHE_DIR_VARIABLE])
    for file in TOKENIZER_FILES.values():
        assert (cache / file.cache_key).is_file(), file.url


def test_apply_to_a_copy_sets_the_cache_variable(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    apply_offline_env(env, tiktoken_cache_dir=tmp_path)
    assert env[CACHE_DIR_VARIABLE] == str(tmp_path)
    assert OFFLINE_ENV.items() <= env.items()


def test_the_contrast_environment_drops_the_cache_variable() -> None:
    assert CACHE_DIR_VARIABLE not in without_offline_env(dict(os.environ))


def test_litellm_token_counting_needs_no_download() -> None:
    """The REA-109 path. The autouse guard and recording proxy fail this test on any attempt.

    LiteLLM loads its tokenizer lazily: the first count copies
    ``CUSTOM_TIKTOKEN_CACHE_DIR`` into ``TIKTOKEN_CACHE_DIR``.
    """
    assert litellm.token_counter(model="gpt-4o-mini", text="one two three") > 0
    assert os.environ["TIKTOKEN_CACHE_DIR"] == os.environ[CACHE_DIR_VARIABLE]
