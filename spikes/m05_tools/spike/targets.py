"""The two providers in scope (D4): their default model, base URL and key variable.

Model and base URL are the app's own values, so the spike asks about exactly
what a session would use.
"""

from dataclasses import dataclass
from typing import Literal

from app.config import DEFAULT_BASETEN_MODEL, Settings
from app.llm.adapters.baseten import BASETEN_API_BASE
from app.llm.adapters.openai import OPENAI_API_BASE

type Provider = Literal["openai", "baseten"]


@dataclass(frozen=True)
class Target:
    provider: Provider
    model: str
    api_base: str
    key_variable: str

    @property
    def litellm_model(self) -> str:
        return f"{self.provider}/{self.model}"


_OPENAI_MODEL = Settings.model_fields["openai_model"].default

TARGETS: dict[str, Target] = {
    "openai": Target("openai", _OPENAI_MODEL, OPENAI_API_BASE, "APP_OPENAI_API_KEY"),
    "baseten": Target("baseten", DEFAULT_BASETEN_MODEL, BASETEN_API_BASE, "APP_BASETEN_API_KEY"),
}
