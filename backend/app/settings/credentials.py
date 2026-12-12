"""Provider API keys, held in process memory only (Architecture §10, M01-T03).

Two sources, resolved per call:

1. a key entered in the UI (``PUT /api/settings/providers/{provider}/key``),
   kept in this object and nowhere else;
2. the env key from settings (``APP_OPENAI_API_KEY``, ``APP_BASETEN_API_KEY``),
   which the user wrote into ``.env`` in plain text.

The memory key wins. Deleting it falls back to the env key. Nothing is written
to the database, to files or to ``os.environ``, so a restart forgets UI keys.

Every key the store holds is registered in ``known_secrets``, so the log
processor removes its exact value from any log line, exception text included.

Concurrency: route handlers run on the event loop, but the gateway's
``key_provider`` may be called from other threads, so a lock guards the dict.
"""

from collections.abc import Callable, Mapping
from threading import Lock
from typing import Literal

from pydantic import SecretStr

from app.observability.logging import KnownSecrets, known_secrets

# The providers M01 supports (D11); M07a adds anthropic and gemini.
PROVIDERS = ("openai", "baseten")

type KeySource = Literal["memory", "env"]


class CredentialStore:
    def __init__(
        self,
        env_keys: Mapping[str, SecretStr | None],
        *,
        secrets: KnownSecrets = known_secrets,
    ) -> None:
        self._env = {p: env_keys.get(p) for p in PROVIDERS}
        self._memory: dict[str, SecretStr] = {}
        self._lock = Lock()
        self._secrets = secrets

    def __repr__(self) -> str:
        return f"CredentialStore(memory={sorted(self._memory)})"

    def _slot(self, provider: str) -> str:
        # One slot per store, so two stores (tests, a restart) never remove each other's key.
        return f"memory:{id(self)}:{provider}"

    @staticmethod
    def _check(provider: str) -> None:
        if provider not in PROVIDERS:
            raise KeyError(provider)

    def set_memory_key(self, provider: str, key: str) -> None:
        self._check(provider)
        with self._lock:
            self._memory[provider] = SecretStr(key)
            self._secrets.put(self._slot(provider), key)

    def delete_memory_key(self, provider: str) -> None:
        self._check(provider)
        with self._lock:
            self._memory.pop(provider, None)
            self._secrets.put(self._slot(provider), None)

    def _resolve(self, provider: str) -> tuple[SecretStr | None, KeySource | None]:
        self._check(provider)
        with self._lock:
            memory = self._memory.get(provider)
        if memory is not None:
            return memory, "memory"
        env = self._env[provider]
        if env is not None and env.get_secret_value():
            return env, "env"
        return None, None

    def key(self, provider: str) -> str | None:
        secret, _ = self._resolve(provider)
        return secret.get_secret_value() if secret is not None else None

    def source(self, provider: str) -> KeySource | None:
        return self._resolve(provider)[1]

    def key_provider(self, provider: str) -> Callable[[], str | None]:
        """The callable the gateway factory takes; it reads the store on every call."""
        self._check(provider)
        return lambda: self.key(provider)
