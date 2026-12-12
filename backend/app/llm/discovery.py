"""Model discovery: which models the user's key can reach (M07 D6; REA-77).

An explicit settings action, never part of a turn, and it sends no interview
content: one ``GET`` to the selected provider's model list with the key in the
``Authorization`` header, nothing else.

**What it does.**

1. Lists the provider's models (``MODEL_LIST_URLS``). ``openai`` and ``baseten``
   both speak the OpenAI list format. Neither documents pagination for this
   list; when a response carries ``has_more: true`` the next page is asked for
   with ``after=<last id>`` (the OpenAI list convention, unverified here), at
   most ``MAX_PAGES`` pages. A longer list is cut there, with a warning.
2. Merges, per model, what is known locally (``describe``, by default
   ``app.llm.gateway.model_metadata``): the capability records, then LiteLLM's
   bundled map, for capabilities, limits and the model's mode.
3. Hides non-chat models (by name, and by LiteLLM's mode when it knows one) and
   models with a ``known_incompatible`` capability that some profile requires
   (D5). Hidden models are not returned.

**Limits (D6).** A 10 s timeout per request, one attempt, no retry: the user
presses the button again. Discovery never uses the gateway's retry loop. A
fresh ``httpx.AsyncClient`` per discovery, with ``trust_env=False``, so no proxy
or certificate variable from the environment redirects the request.

**Errors.** No key is ``provider_key_missing`` before any request. 401, 403 and
a 429 that names the quota are the M01 permanent codes; everything else
(timeouts, network errors, other statuses, a body that is not a model list) is
``discovery_failed``. For ``baseten``, whose list endpoint is unverified, those
other failures give only the configured model, with a warning (approved for
REA-77: key problems are still errors, so a wrong key is never hidden).
Nothing about the response body or the error text is logged: only the
provider, the code, the HTTP status and the error type.

**Fake mode** (``APP_LLM_ADAPTER=fake``) makes no request at all: the result is
the configured model, with a warning (approved for REA-77).

**Cache.** In memory, per provider, for one hour. It is cleared when that
provider's key is changed or deleted, and by a restart. Session creation reads
it to accept a non-default model (D7). Nothing is persisted.
"""

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, NoReturn

import httpx
import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from app.config import Settings
from app.llm.capabilities import check_eligibility, required_for_profile
from app.llm.contracts import Capability, CapabilityStatus, Profile
from app.llm.gateway import ModelMetadata, model_metadata
from app.settings.credentials import CredentialStore

logger = structlog.stdlib.get_logger(__name__)

# The model list of each provider. Baseten's is the Model API base of the
# adapter (``app.llm.adapters.baseten.BASETEN_API_BASE``; a test keeps them
# equal) and is unverified (D6). M07a adds anthropic and gemini with their own
# clients (REA-61, REA-69).
MODEL_LIST_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1/models",
    "baseten": "https://inference.baseten.co/v1/models",
}
DISCOVERY_TIMEOUT_SECONDS = 10.0
MAX_PAGES = 10
CACHE_TTL_SECONDS = 3600
# D6: providers whose list may fail without it being the user's fault; they
# fall back to the configured model.
_FALLBACK_PROVIDERS = frozenset({"baseten"})

type DiscoveryErrorCode = Literal[
    "provider_key_missing",
    "provider_auth_failed",
    "provider_permission_denied",
    "provider_quota_exhausted",
    "discovery_failed",
]

_MESSAGES: dict[DiscoveryErrorCode, str] = {
    "provider_key_missing": "No API key is configured for this provider.",
    "provider_auth_failed": "The provider rejected the API key.",
    "provider_permission_denied": "The API key may not list this provider's models.",
    "provider_quota_exhausted": "The provider account has no quota left.",
    "discovery_failed": "The provider's model list could not be read. Try again.",
}

# D6: non-chat models, by a word of their name. Whole words between separators,
# so ``live`` does not hide a name that merely contains those letters.
_NON_CHAT_WORDS = frozenset(
    {
        "embedding",
        "embeddings",
        "image",
        "tts",
        "whisper",
        "transcribe",
        "realtime",
        "live",
        "moderation",
        "audio",
        "dall",
    }
)
# LiteLLM modes that answer chat completions; any other known mode is hidden.
_CHAT_MODES = frozenset({"chat", "responses"})
_PROFILES: tuple[Profile, ...] = ("fast", "balanced", "quality")
_REQUIRED_ANYWHERE: tuple[Capability, ...] = tuple(
    dict.fromkeys(c for p in _PROFILES for c in required_for_profile(p))
)


class DiscoveryError(Exception):
    """A discovery the user has to act on; ``message`` is fixed text."""

    def __init__(self, code: DiscoveryErrorCode) -> None:
        super().__init__(_MESSAGES[code])
        self.code: DiscoveryErrorCode = code
        self.message = _MESSAGES[code]


class DiscoveredModel(BaseModel):
    """One response item (D6). ``capabilities`` is empty when nothing was checked (fake mode)."""

    model_config = ConfigDict(frozen=True)

    model_id: str
    display_name: str
    max_input_tokens: int | None
    max_output_tokens: int | None
    capabilities: dict[Capability, CapabilityStatus]
    eligible: bool
    warnings: list[str]


class DiscoveryResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    discovered_at: datetime
    models: list[DiscoveredModel]
    warnings: list[str]


class _ListedModel(BaseModel):
    id: str


class _ModelPage(BaseModel):
    """The OpenAI list shape; unknown fields are ignored."""

    data: list[_ListedModel]
    has_more: bool = False


@dataclass(frozen=True)
class _Cached:
    result: DiscoveryResult
    expires_at: float


def is_non_chat_name(model_id: str) -> bool:
    words = set(re.split(r"[-_./:]+", model_id.lower()))
    return bool(words & _NON_CHAT_WORDS)


class ModelDiscoveryService:
    def __init__(
        self,
        settings: Settings,
        credentials: CredentialStore,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        describe: Callable[[str, str], ModelMetadata | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``transport`` replaces the network in tests; ``describe`` replaces the local
        metadata lookup (``model_metadata``)."""
        self._settings = settings
        self._credentials = credentials
        self._transport = transport
        self._describe = describe or (
            lambda provider, model: model_metadata(settings, provider, model)
        )
        self._clock = clock
        self._cache: dict[str, _Cached] = {}
        # Bumped by ``clear``: a discovery that started before a key change does
        # not cache what it read with the old key.
        self._generation: dict[str, int] = {}

    # --- cache ---------------------------------------------------------------------------

    def cached(self, provider: str) -> DiscoveryResult | None:
        """The last result, or ``None`` if discovery has not run or its hour has passed."""
        entry = self._cache.get(provider)
        if entry is None:
            return None
        if self._clock() >= entry.expires_at:
            del self._cache[provider]
            return None
        return entry.result

    def is_discovered(self, provider: str, model: str) -> bool:
        """True when ``model`` is in ``provider``'s current result (D7)."""
        result = self.cached(provider)
        return result is not None and any(m.model_id == model for m in result.models)

    def clear(self, provider: str) -> None:
        """Forgets ``provider``'s result: its key changed or was deleted (D6)."""
        self._cache.pop(provider, None)
        self._generation[provider] = self._generation.get(provider, 0) + 1

    # --- discovery -------------------------------------------------------------------------

    async def discover(self, provider: str) -> DiscoveryResult:
        if provider not in MODEL_LIST_URLS:
            raise ValueError(f"unsupported provider {provider!r}")
        generation = self._generation.get(provider, 0)
        if self._settings.llm_adapter == "fake":
            result = self._fake_default(provider)
        else:
            result = await self._discover(provider)
        if self._generation.get(provider, 0) == generation:
            self._cache[provider] = _Cached(result, self._clock() + CACHE_TTL_SECONDS)
        logger.info("model_discovery_done", provider=provider, models=len(result.models))
        return result

    async def _discover(self, provider: str) -> DiscoveryResult:
        key = self._credentials.key(provider)
        if key is None:
            raise DiscoveryError("provider_key_missing")
        try:
            model_ids, cut = await self._list(provider, key)
        except DiscoveryError as exc:
            if exc.code == "discovery_failed" and provider in _FALLBACK_PROVIDERS:
                return await self._only_default(
                    provider,
                    "The provider's model list could not be read; only the configured "
                    "model is listed.",
                )
            raise
        warnings = (
            [f"The provider listed more than {MAX_PAGES} pages; the rest is not shown."]
            if cut
            else []
        )
        models = await asyncio.to_thread(self._items, provider, model_ids)
        return DiscoveryResult(
            provider=provider, discovered_at=datetime.now(UTC), models=models, warnings=warnings
        )

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(DISCOVERY_TIMEOUT_SECONDS),
            trust_env=False,
            follow_redirects=False,
        )

    async def _list(self, provider: str, key: str) -> tuple[list[str], bool]:
        """Every listed model ID, and whether the page cap cut the list."""
        ids: list[str] = []
        params: dict[str, str] = {}
        async with self._client() as client:
            for _ in range(MAX_PAGES):
                page = await self._get_page(client, provider, key, params)
                ids.extend(item.id for item in page.data)
                if not page.has_more or not page.data:
                    return ids, False
                params = {"after": page.data[-1].id}
        return ids, True

    async def _get_page(
        self, client: httpx.AsyncClient, provider: str, key: str, params: dict[str, str]
    ) -> _ModelPage:
        try:
            response = await client.get(
                MODEL_LIST_URLS[provider],
                params=params,
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            # The type only: the message can name the URL and connection details.
            self._fail(provider, "discovery_failed", error_type=type(exc).__name__)
        if response.status_code != 200:
            self._fail(provider, _status_code(response), status=response.status_code)
        try:
            return _ModelPage.model_validate(response.json())
        except ValueError, ValidationError:
            self._fail(provider, "discovery_failed", status=200, error_type="invalid_body")

    @staticmethod
    def _fail(
        provider: str,
        code: DiscoveryErrorCode,
        *,
        status: int | None = None,
        error_type: str | None = None,
    ) -> NoReturn:
        logger.warning(
            "model_discovery_failed",
            provider=provider,
            code=code,
            status=status,
            error_type=error_type,
        )
        raise DiscoveryError(code)

    def _items(self, provider: str, model_ids: list[str]) -> list[DiscoveredModel]:
        items: dict[str, DiscoveredModel] = {}
        for model_id in model_ids:
            if model_id in items or is_non_chat_name(model_id):
                continue
            item = self._item(provider, model_id)
            if item is not None:
                items[model_id] = item
        return [items[k] for k in sorted(items)]

    def _item(self, provider: str, model_id: str) -> DiscoveredModel | None:
        """The merged item, or ``None`` when the model is hidden."""
        metadata = self._describe(provider, model_id)
        if metadata is None:  # nothing to check (fake mode)
            return DiscoveredModel(
                model_id=model_id,
                display_name=model_id,
                max_input_tokens=None,
                max_output_tokens=None,
                capabilities={},
                eligible=True,
                warnings=[],
            )
        if metadata.mode is not None and metadata.mode not in _CHAT_MODES:
            return None
        verdict = check_eligibility(metadata.capabilities, _REQUIRED_ANYWHERE).verdict
        if verdict == "incompatible":
            return None
        return DiscoveredModel(
            model_id=model_id,
            # Neither list gives a display name: the ID is the name.
            display_name=model_id,
            max_input_tokens=metadata.window.max_input_tokens,
            max_output_tokens=metadata.window.max_output_tokens,
            capabilities=metadata.capabilities.statuses(),
            eligible=True,
            warnings=list(metadata.capabilities.warnings),
        )

    def _fake_default(self, provider: str) -> DiscoveryResult:
        """Fake mode: the configured model, unchecked (fake mode never reads LiteLLM)."""
        default = self._settings.model_for(provider)
        models = (
            [
                DiscoveredModel(
                    model_id=default,
                    display_name=default,
                    max_input_tokens=None,
                    max_output_tokens=None,
                    capabilities={},
                    eligible=True,
                    warnings=[],
                )
            ]
            if default
            else []
        )
        return DiscoveryResult(
            provider=provider,
            discovered_at=datetime.now(UTC),
            models=models,
            warnings=["Fake mode: no provider was contacted; only the configured model is listed."],
        )

    async def _only_default(self, provider: str, warning: str) -> DiscoveryResult:
        default = self._settings.model_for(provider)
        models = await asyncio.to_thread(self._items, provider, [default] if default else [])
        return DiscoveryResult(
            provider=provider, discovered_at=datetime.now(UTC), models=models, warnings=[warning]
        )


def _status_code(response: httpx.Response) -> DiscoveryErrorCode:
    if response.status_code == 401:
        return "provider_auth_failed"
    if response.status_code == 403:
        return "provider_permission_denied"
    if response.status_code == 429 and _error_code(response) == "insufficient_quota":
        return "provider_quota_exhausted"
    return "discovery_failed"


def _error_code(response: httpx.Response) -> str | None:
    """OpenAI's ``error.code``, read only to tell a quota from a rate limit."""
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None
