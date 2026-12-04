"""The eval-only Baseten adapter for ``reasoning_effort: none`` arms (REA-45).

Approved on 2026-12-02: the "none" variant of the reasoning experiment goes
through a subclass in ``evals/``; the app's D11 table stays unchanged.
"""

import os
import subprocess
import sys

import pytest

from app.config import Settings
from app.llm.adapters.baseten import REASONING_EFFORT, BasetenAdapter
from app.llm.contracts import ChatMessage, LlmRequest, ModelConfig, PromptRef, Task
from app.settings.credentials import CredentialStore
from evals.experiment import DECISION_FIRST_PROMPT, REPO_ROOT, Arm
from evals.runners.decision import _gateway_factory
from evals.runners.reasoning import NoReasoningBasetenAdapter, no_reasoning_gateway


def _request(task: Task) -> LlmRequest:
    return LlmRequest(
        provider="baseten",
        model="some/model",
        messages=[ChatMessage(role="user", content="hi")],
        task=task,
        profile="fast",
        max_output_tokens=16,
        prompt_ref=PromptRef(prompt_id="decision", prompt_version="2", prompt_sha256="0" * 64),
    )


@pytest.mark.parametrize("task", ["decision", "response", "baseline_response"])
def test_every_task_sends_reasoning_effort_none(task: Task) -> None:
    options = NoReasoningBasetenAdapter(key_provider=lambda: None).call_options(_request(task))
    assert options["reasoning_effort"] == "none"
    # Everything else is the runtime adapter's (REA-39 L1 among them).
    runtime = BasetenAdapter.call_options(_request(task))
    assert {k: v for k, v in options.items() if k != "reasoning_effort"} == {
        k: v for k, v in runtime.items() if k != "reasoning_effort"
    }


def test_the_runtime_d11_table_is_unchanged() -> None:
    assert REASONING_EFFORT == {"baseline_response": "none"}
    assert "reasoning_effort" not in BasetenAdapter.call_options(_request("decision"))
    assert "reasoning_effort" not in BasetenAdapter.call_options(_request("response"))


def test_the_gateway_uses_the_adapter_for_baseten_only() -> None:
    gateway = no_reasoning_gateway(
        provider="baseten",
        model_config=ModelConfig.single("some/model"),
        key_provider=lambda: None,
        recorder=None,
    )
    assert gateway.session_provider == "baseten"
    assert isinstance(gateway._adapter, NoReasoningBasetenAdapter)  # the one thing it changes
    with pytest.raises(ValueError, match="baseten"):
        no_reasoning_gateway(
            provider="openai",
            model_config=ModelConfig.single("some/model"),
            key_provider=lambda: None,
            recorder=None,
        )


def _environment() -> dict[str, str]:
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = "postgresql+asyncpg://u:p@127.0.0.1:1/db"
    environment["PYTHONPATH"] = str(REPO_ROOT)
    return environment


def test_the_app_never_imports_the_eval_adapter() -> None:
    """The variant is reachable from evals only, never from a running app."""
    code = (
        "import sys; import app.main; "
        "assert 'evals.runners.reasoning' not in sys.modules; "
        "assert not any(m.startswith('evals') for m in sys.modules)"
    )
    result = subprocess.run(  # noqa: S603  # fixed arguments, test only
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=_environment(),
    )
    assert result.returncode == 0, result.stderr


def _live_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", llm_adapter="litellm"
    )


@pytest.mark.parametrize(
    ("effort", "adapter"), [("none", NoReasoningBasetenAdapter), ("runtime", BasetenAdapter)]
)
def test_a_live_arm_builds_its_gateway_on_the_adapter_its_effort_names(
    effort: str, adapter: type
) -> None:
    arm = Arm(
        id="decision",
        workflow_version="decision-first@3",
        prompt=DECISION_FIRST_PROMPT,
        component="decision",
        reasoning_effort=effort,  # type: ignore[arg-type]
    )
    factory = _gateway_factory(_live_settings(), CredentialStore({}), arm, None)
    gateway = factory("baseten", ModelConfig.single("some/model"), None, None)  # type: ignore[arg-type]
    assert type(gateway._adapter) is adapter


def test_fake_mode_ignores_the_effort_and_never_builds_a_provider_adapter() -> None:
    arm = Arm(
        id="decision",
        workflow_version="decision-first@3",
        prompt=DECISION_FIRST_PROMPT,
        component="decision",
        reasoning_effort="none",
    )
    settings = Settings(  # type: ignore[call-arg]
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", llm_adapter="fake"
    )
    factory = _gateway_factory(settings, CredentialStore({}), arm, "{}")
    gateway = factory("baseten", ModelConfig.single("some/model"), None, None)  # type: ignore[arg-type]
    assert gateway.adapter_name == "fake"
