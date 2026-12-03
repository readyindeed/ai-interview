"""An eval-only Baseten adapter that sends ``reasoning_effort="none"`` (REA-45).

The reasoning experiment (``evals/experiments/m02_baseten_reasoning_effort_live.yaml``)
compares Baseten's default reasoning with ``"none"`` for the ``decision`` and
``response`` tasks. The app's D11 table (``app.llm.adapters.baseten.REASONING_EFFORT``)
sends ``"none"`` only for ``baseline_response``, and it stays that way: this
subclass changes ``call_options`` for the runs of one experiment arm and nothing
else. Approved on 2026-12-02 instead of an override field in the gateway, so no
runtime code can reach it; ``test_evals_reasoning_adapter`` checks that the app
never imports ``evals``.

A result of this experiment never changes D11 by itself: a change needs human
review and a separate approval.

Imported for a live ``reasoning_effort: none`` arm and when recording live
Baseten reasoning configuration: the Baseten adapter imports LiteLLM.
"""

from collections.abc import Callable
from typing import Any

from app.llm.adapters.baseten import BASETEN_PROVIDER, REASONING_EFFORT, BasetenAdapter
from app.llm.contracts import LlmRequest, ModelConfig, Task
from app.llm.gateway import AttemptRecorder, LlmGateway


def runtime_reasoning_effort(task: Task) -> str:
    """The D11 wire setting; omitted means an unknown provider default.

    Kept in the one eval module allowed to inspect the Baseten adapter. This
    describes configuration, never the provider's hidden reasoning level.
    """
    return REASONING_EFFORT.get(task, "provider_default")


class NoReasoningBasetenAdapter(BasetenAdapter):
    """The Baseten adapter with ``reasoning_effort="none"`` for every task."""

    @staticmethod
    def call_options(request: LlmRequest) -> dict[str, Any]:
        options = BasetenAdapter.call_options(request)
        options["reasoning_effort"] = "none"
        return options


def no_reasoning_gateway(
    *,
    provider: str,
    model_config: ModelConfig,
    key_provider: Callable[[], str | None],
    recorder: AttemptRecorder | None,
) -> LlmGateway:
    """A session gateway like ``create_gateway``'s, on ``NoReasoningBasetenAdapter``."""
    if provider != BASETEN_PROVIDER:
        raise ValueError("reasoning_effort none is a baseten experiment")
    adapter = NoReasoningBasetenAdapter(key_provider=key_provider)
    return LlmGateway(provider, adapter, model_config=model_config, recorder=recorder)
