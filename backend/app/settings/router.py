"""Provider key and model routes (M01-T03; M07 D6, REA-77). Status only: a key, or
any part of it, is never returned.

* ``GET /settings/providers``: per provider, whether a key is configured, where
  it comes from, the default models and their capability status: the worst D4
  status among the capabilities the profiles require (M07 A1; ``null`` in fake
  mode, where nothing is checked).
* ``PUT /settings/providers/{provider}/key``: stores a UI key in memory after a
  format check. No network call: the key is first used by a real call. It
  clears the provider's discovery cache (D6).
* ``DELETE /settings/providers/{provider}/key``: forgets the memory key; an env
  key stays. It clears the provider's discovery cache too.
* ``POST /settings/providers/{provider}/models/discover``: lists the models the
  key can reach (``app.llm.discovery``). The only outbound call here, and only
  to the selected provider; no interview content. 409 ``provider_key_missing``,
  502 for what the provider answered (``provider_auth_failed``,
  ``provider_permission_denied``, ``provider_quota_exhausted``,
  ``discovery_failed``).
* ``GET /settings/providers/{provider}/models``: the cached result, or 404
  ``discovery_not_run``. Never a network call.

PUT, DELETE and POST are unsafe methods, so ``OriginMiddleware`` applies the M00
D7 CSRF checks before they get here. The request body is never logged.
"""

import asyncio

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr

from app.api.errors import ErrorBody, error_response
from app.config import Settings
from app.llm.capabilities import required_for_profile
from app.llm.contracts import Capability, CapabilityStatus, ModelCapabilities, ModelConfig
from app.llm.discovery import DiscoveryError, DiscoveryResult, ModelDiscoveryService
from app.llm.gateway import model_capabilities
from app.settings.credentials import PROVIDERS, CredentialStore, KeySource
from app.settings.key_format import API_KEY_FORMAT_RULE, is_valid_api_key

router = APIRouter(tags=["settings"])


class ProviderModels(BaseModel):
    fast: str
    balanced: str
    quality: str


class ProviderStatus(BaseModel):
    provider: str
    key_configured: bool
    # False in fake mode (APP_LLM_ADAPTER=fake): sessions start without a key,
    # because no provider is ever called. The UI uses it to enable Start (REA-86).
    key_required: bool
    key_source: KeySource | None
    models: ProviderModels | None
    capability_status: CapabilityStatus | None


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: StrictStr


def _credentials(request: Request) -> CredentialStore:
    store: CredentialStore = request.app.state.credentials
    return store


def _discovery(request: Request) -> ModelDiscoveryService:
    service: ModelDiscoveryService = request.app.state.discovery
    return service


# Worst first: the status the settings page shows for a model (S9, REA-77).
_SEVERITY: tuple[CapabilityStatus, ...] = (
    "known_incompatible",
    "unknown",
    "unverified",
    "verified",
)
_REQUIRED: tuple[Capability, ...] = tuple(
    dict.fromkeys(
        c for profile in ("fast", "balanced", "quality") for c in required_for_profile(profile)
    )
)


def worst_required_status(capabilities: ModelCapabilities) -> CapabilityStatus:
    statuses = {capabilities.status(c) for c in _REQUIRED}
    return next(status for status in _SEVERITY if status in statuses)


async def _status(settings: Settings, store: CredentialStore, provider: str) -> ProviderStatus:
    model = settings.model_for(provider)
    capability = None
    if model is not None:
        # The first check imports LiteLLM (seconds); keep it off the event loop.
        capabilities = await asyncio.to_thread(model_capabilities, settings, provider, model)
        if capabilities is not None:
            capability = worst_required_status(capabilities)
    source = store.source(provider)
    return ProviderStatus(
        provider=provider,
        key_configured=source is not None,
        key_required=settings.llm_adapter != "fake",
        key_source=source,
        models=ProviderModels(**ModelConfig.single(model).model_dump()) if model else None,
        capability_status=capability,
    )


def _unknown_provider() -> JSONResponse:
    return error_response(404, "unknown_provider", "Unknown provider.")


@router.get("/settings/providers")
async def list_providers(request: Request) -> list[ProviderStatus]:
    settings: Settings = request.app.state.settings
    store = _credentials(request)
    return [await _status(settings, store, provider) for provider in PROVIDERS]


@router.put(
    "/settings/providers/{provider}/key",
    status_code=204,
    response_class=Response,
    responses={404: {"model": ErrorBody}, 422: {"model": ErrorBody}},
)
async def put_provider_key(provider: str, body: KeyBody, request: Request) -> Response:
    if provider not in PROVIDERS:
        return _unknown_provider()
    if not is_valid_api_key(body.api_key):
        return error_response(
            422, "invalid_api_key_format", f"The API key must be {API_KEY_FORMAT_RULE}."
        )
    _credentials(request).set_memory_key(provider, body.api_key)
    _discovery(request).clear(provider)
    return Response(status_code=204)


@router.delete(
    "/settings/providers/{provider}/key",
    status_code=204,
    response_class=Response,
    responses={404: {"model": ErrorBody}},
)
async def delete_provider_key(provider: str, request: Request) -> Response:
    if provider not in PROVIDERS:
        return _unknown_provider()
    _credentials(request).delete_memory_key(provider)
    _discovery(request).clear(provider)
    return Response(status_code=204)


def _discovery_error(exc: DiscoveryError) -> JSONResponse:
    status = 409 if exc.code == "provider_key_missing" else 502
    return error_response(status, exc.code, exc.message)


@router.post(
    "/settings/providers/{provider}/models/discover",
    responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}, 502: {"model": ErrorBody}},
)
async def discover_models(provider: str, request: Request) -> JSONResponse:
    if provider not in PROVIDERS:
        return _unknown_provider()
    try:
        result = await _discovery(request).discover(provider)
    except DiscoveryError as exc:
        return _discovery_error(exc)
    return _result(result)


@router.get("/settings/providers/{provider}/models", responses={404: {"model": ErrorBody}})
async def list_models(provider: str, request: Request) -> JSONResponse:
    if provider not in PROVIDERS:
        return _unknown_provider()
    result = _discovery(request).cached(provider)
    if result is None:
        return error_response(
            404, "discovery_not_run", "No model list yet. Run discovery for this provider."
        )
    return _result(result)


def _result(result: DiscoveryResult) -> JSONResponse:
    return JSONResponse(result.model_dump(mode="json"))
