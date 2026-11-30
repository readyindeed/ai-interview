"""Provider key routes (M01-T03). Status only: a key, or any part of it, is never returned.

* ``GET /settings/providers``: per provider, whether a key is configured, where
  it comes from, the session models and their capability status.
* ``PUT /settings/providers/{provider}/key``: stores a UI key in memory after a
  format check. No network call: the key is first used by a real interview call.
* ``DELETE /settings/providers/{provider}/key``: forgets the memory key; an env key stays.

PUT and DELETE are unsafe methods, so ``OriginMiddleware`` applies the M00 D7
CSRF checks before they get here. The request body is never logged.
"""

import asyncio
import re

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr

from app.api.errors import ErrorBody, error_response
from app.config import Settings
from app.llm.contracts import CapabilityStatus, ModelConfig
from app.llm.gateway import model_capability
from app.settings.credentials import PROVIDERS, CredentialStore, KeySource

router = APIRouter(tags=["settings"])

# Printable ASCII without the space (0x21-0x7E), 20 to 512 characters. A format
# check only: whether the provider accepts the key is not known until a call.
_KEY_FORMAT = re.compile(r"[\x21-\x7e]{20,512}")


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


async def _status(settings: Settings, store: CredentialStore, provider: str) -> ProviderStatus:
    model = settings.model_for(provider)
    capability = None
    if model is not None:
        # The first check imports LiteLLM (seconds); keep it off the event loop.
        capability = await asyncio.to_thread(model_capability, settings, provider, model)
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
    if not _KEY_FORMAT.fullmatch(body.api_key):
        return error_response(
            422,
            "invalid_api_key_format",
            "The API key must be 20 to 512 printable ASCII characters without spaces.",
        )
    _credentials(request).set_memory_key(provider, body.api_key)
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
    return Response(status_code=204)
