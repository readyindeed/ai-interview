"""The D1 model ID rule (M07 D1, D7; REA-77).

A session's model IDs are the provider's own IDs. The gateway builds the LiteLLM
string itself (``<provider>/<id>``), so an ID that starts with a LiteLLM provider
prefix would route the call somewhere else (``vertex_ai/`` to Vertex AI,
``openai/`` to OpenAI from a Baseten session). Such an ID is refused, never
stripped. A Baseten ID may hold one ``/`` (``organisation/model``).
"""

import re
from typing import Literal

MODEL_ID_MAX_CHARS = 128
_MODEL_ID = re.compile(r"^[A-Za-z0-9._:-]+(/[A-Za-z0-9._:-]+)?$")
# D1: LiteLLM provider prefixes that route a call away from the session's provider.
LITELLM_PROVIDER_PREFIXES = frozenset(
    {"vertex_ai", "bedrock", "azure", "openai", "anthropic", "gemini", "baseten", "openrouter"}
)

type ModelIdCheck = Literal["ok", "provider_prefix", "invalid"]


def check_model_id(model: str) -> ModelIdCheck:
    head, slash, _ = model.partition("/")
    if slash and head.lower() in LITELLM_PROVIDER_PREFIXES:
        return "provider_prefix"
    if len(model) > MODEL_ID_MAX_CHARS or not _MODEL_ID.fullmatch(model):
        return "invalid"
    return "ok"
