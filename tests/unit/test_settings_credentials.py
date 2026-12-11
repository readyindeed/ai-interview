"""In-memory credential store (REA-51): memory key first, then env, never persisted."""

import asyncio
import os
from collections.abc import Iterator

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.llm.contracts import ModelConfig
from app.llm.gateway import (
    LlmGateway,
    create_gateway,
    model_capability,
    structured_output_support,
)
from app.observability.logging import known_secrets
from app.settings.credentials import PROVIDERS, CredentialStore
from tests.conftest import SENTINEL_DATABASE_URL
from tests.outbound_guard import OutboundGuard

ENV_KEY = "SENTINEL-env-key-aaaaaaaaaaaaaaaaaaaa"
MEMORY_KEY = "SENTINEL-memory-key-bbbbbbbbbbbbbbbbbb"


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    known_secrets.clear()
    yield
    known_secrets.clear()


def _store(**env: str) -> CredentialStore:
    return CredentialStore({p: SecretStr(v) for p, v in env.items()})


def test_the_providers_are_openai_and_baseten() -> None:
    assert PROVIDERS == ("openai", "baseten")


def test_no_key_anywhere() -> None:
    store = _store()
    for provider in PROVIDERS:
        assert store.key(provider) is None
        assert store.source(provider) is None


def test_env_key_is_used_when_no_memory_key_is_set() -> None:
    store = _store(openai=ENV_KEY)
    assert store.key("openai") == ENV_KEY
    assert store.source("openai") == "env"
    assert store.source("baseten") is None


def test_memory_key_wins_over_env_and_delete_falls_back_to_env() -> None:
    store = _store(openai=ENV_KEY)
    store.set_memory_key("openai", MEMORY_KEY)
    assert (store.key("openai"), store.source("openai")) == (MEMORY_KEY, "memory")
    store.delete_memory_key("openai")
    assert (store.key("openai"), store.source("openai")) == (ENV_KEY, "env")


def test_deleting_a_missing_memory_key_is_a_no_op() -> None:
    store = _store()
    store.delete_memory_key("baseten")
    assert store.source("baseten") is None


def test_unknown_provider_is_rejected() -> None:
    with pytest.raises(KeyError):
        _store().set_memory_key("anthropic", MEMORY_KEY)


def test_a_new_store_does_not_know_the_old_memory_key() -> None:
    """A restart (new store) forgets UI keys: they live only in this process's memory."""
    _store(openai=ENV_KEY).set_memory_key("openai", MEMORY_KEY)
    fresh = _store(openai=ENV_KEY)
    assert (fresh.key("openai"), fresh.source("openai")) == (ENV_KEY, "env")


def test_keys_are_never_put_into_the_process_environment() -> None:
    before = dict(os.environ)
    store = _store(openai=ENV_KEY)
    store.set_memory_key("baseten", MEMORY_KEY)
    assert dict(os.environ) == before
    assert MEMORY_KEY not in repr(store) and ENV_KEY not in repr(store)


def test_store_keys_are_registered_for_log_scrubbing_and_removed_on_delete() -> None:
    store = _store()
    store.set_memory_key("openai", MEMORY_KEY)
    assert MEMORY_KEY in known_secrets.values()
    store.delete_memory_key("openai")
    assert MEMORY_KEY not in known_secrets.values()


def test_two_stores_do_not_unregister_each_others_keys() -> None:
    first, second = _store(), _store()
    first.set_memory_key("openai", MEMORY_KEY)
    second.set_memory_key("openai", MEMORY_KEY)
    second.delete_memory_key("openai")
    assert MEMORY_KEY in known_secrets.values(), "first still holds it"


async def test_concurrent_set_and_delete_leave_a_consistent_state() -> None:
    store = _store(openai=ENV_KEY)
    keys = [f"SENTINEL-concurrent-{i:04d}-cccccccccccc" for i in range(50)]

    async def flip(key: str) -> None:
        await asyncio.to_thread(store.set_memory_key, "openai", key)
        await asyncio.to_thread(store.delete_memory_key, "openai")

    await asyncio.gather(*(flip(k) for k in keys))
    assert (store.key("openai"), store.source("openai")) == (ENV_KEY, "env")
    assert known_secrets.values() == set(), "no memory key is left registered"


def test_key_provider_reads_the_store_on_every_call() -> None:
    store = _store()
    key_provider = store.key_provider("openai")
    assert key_provider() is None
    store.set_memory_key("openai", MEMORY_KEY)
    assert key_provider() == MEMORY_KEY


def test_the_gateway_factory_accepts_the_store_as_key_provider() -> None:
    settings = Settings(database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]
    gateway = create_gateway(
        settings=settings,
        provider="openai",
        model_config=ModelConfig.single("gpt-5.4-mini"),
        key_provider=_store().key_provider("openai"),
    )
    assert isinstance(gateway, LlmGateway)


# --- model_capability (approved: lazy, through the gateway module) --------------------


def _settings(adapter: str) -> Settings:
    return Settings(database_url=SENTINEL_DATABASE_URL, llm_adapter=adapter)  # type: ignore[arg-type]


def test_model_capability_for_openai_uses_the_local_model_map() -> None:
    assert model_capability(_settings("litellm"), "openai", "gpt-5.4-mini") == "verified"
    assert model_capability(_settings("litellm"), "openai", "not-a-real-model") == "unverified"


def test_model_capability_is_unknown_in_fake_mode() -> None:
    assert model_capability(_settings("fake"), "openai", "gpt-5.4-mini") is None
    assert model_capability(_settings("fake"), "baseten", "some-model") is None


def test_model_capability_of_baseten_models(no_outbound: OutboundGuard) -> None:
    # REA-76: the Baseten branch reads LiteLLM's local map, like OpenAI's.
    default = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
    assert model_capability(_settings("litellm"), "baseten", default) == "verified"
    assert model_capability(_settings("litellm"), "baseten", "some-model") == "unverified"


# --- structured_output_support (M06 A22, REA-37) ---------------------------------------


def test_structured_output_support_reads_the_local_model_map(no_outbound: OutboundGuard) -> None:
    litellm = _settings("litellm")
    assert structured_output_support(litellm, "openai", "gpt-5.4-mini") == "supported"
    assert structured_output_support(litellm, "openai", "not-a-real-model") == "unknown"
    assert structured_output_support(litellm, "baseten", "some-model") == "unknown"


def test_structured_output_support_is_not_checked_in_fake_mode() -> None:
    assert structured_output_support(_settings("fake"), "openai", "gpt-5.4-mini") is None


def test_structured_output_support_refuses_another_provider() -> None:
    with pytest.raises(ValueError, match="unsupported provider"):
        structured_output_support(_settings("fake"), "other", "m")
