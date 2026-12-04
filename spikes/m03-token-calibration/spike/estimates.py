"""Local estimates through the app's own path (REA-36, M03 D8, D9).

``estimate`` fits a pack with ``app.context.compression.fit_for_gateway`` and
renders it with ``app.interview.workflow.prompts.render_pack``, exactly as the
app does before a call. The count goes ``GatewayTokenCounter`` →
``LlmGateway.count_input_tokens`` → the provider adapter →
``litellm_common.count_message_tokens`` (``litellm.token_counter``, local). The
app's adapter module sets the offline environment and the verified tiktoken
cache before it imports LiteLLM (REA-109), so nothing is downloaded.
"""

from dataclasses import dataclass
from typing import Any

from app.context.compression import fit_for_gateway
from app.interview.workflow.prompts import render_pack
from app.llm.adapters.baseten import BasetenAdapter
from app.llm.adapters.openai import OpenAIAdapter
from app.llm.contracts import ChatMessage, ModelConfig
from app.llm.gateway import AttemptRecorder, LlmGateway
from app.llm.ports import LlmAdapter

from spike.packs import PackSpec, build_pack
from spike.targets import Target


def real_adapter(target: Target, key: str | None = None) -> LlmAdapter:
    """The app's adapter for ``target``. Without a key it can count but never call."""

    def key_provider() -> str | None:
        return key

    if target.provider == "openai":
        return OpenAIAdapter(key_provider=key_provider)
    if target.provider == "baseten":
        return BasetenAdapter(key_provider=key_provider)
    raise ValueError(f"unknown provider {target.provider!r}")


def gateway_for(
    target: Target, adapter: LlmAdapter | None = None, recorder: AttemptRecorder | None = None
) -> LlmGateway:
    return LlmGateway(
        target.provider,
        adapter or real_adapter(target),
        model_config=ModelConfig.single(target.model),
        recorder=recorder,
    )


@dataclass(frozen=True)
class Estimate:
    pack: str
    task: str
    estimated_input_tokens: int
    input_budget: int
    tokenizer_fallback: bool
    # Every item's action; ``{"kept"}`` when no compression ran.
    actions: set[str]
    messages: list[ChatMessage]
    context_meta: dict[str, Any]


async def estimate(target: Target, spec: PackSpec, gateway: LlmGateway | None = None) -> Estimate:
    gateway = gateway or gateway_for(target)
    fitted = await fit_for_gateway(build_pack(spec), gateway=gateway, render=render_pack)
    meta = fitted.meta
    return Estimate(
        pack=spec.id,
        task=spec.task,
        estimated_input_tokens=meta.estimated_input_tokens,
        input_budget=meta.input_budget,
        tokenizer_fallback=meta.tokenizer_fallback,
        actions={item.action for item in meta.items},
        messages=fitted.messages,
        context_meta=meta.model_dump(mode="json"),
    )
