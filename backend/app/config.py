"""Application settings, read from ``APP_*`` environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.settings.key_format import API_KEY_FORMAT_RULE, is_valid_api_key

Environment = Literal["production", "development"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost")
# M01 D11: the Baseten Model API model, from the REA-39 spike; approved by the
# developer on 2026-11-30 (REA-76).
DEFAULT_BASETEN_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
PRODUCTION_ORIGINS = ("http://127.0.0.1:8000", "http://localhost:8000")
DEVELOPMENT_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173")


def _default_allowed_origins(data: dict[str, Any]) -> list[str]:
    """Production origins, plus the Vite dev server origins in development."""
    origins = list(PRODUCTION_ORIGINS)
    if data.get("env") == "development":
        origins.extend(DEVELOPMENT_ORIGINS)
    return origins


class Settings(BaseSettings):
    """Typed configuration.

    List values are read from the environment as JSON, for example
    ``APP_ALLOWED_ORIGINS='["http://127.0.0.1:8000"]'``.
    """

    # hide_input_in_errors: a validation error never quotes a value. Settings hold
    # secrets (keys, the database URL), and they fail before the log redaction
    # knows those values (REA-116).
    model_config = SettingsConfigDict(
        env_prefix="APP_", extra="ignore", frozen=True, hide_input_in_errors=True
    )

    # `env` is declared first so the origins default factory can see it.
    env: Environment = "production"
    database_url: SecretStr
    allowed_hosts: list[str] = Field(default_factory=lambda: list(DEFAULT_ALLOWED_HOSTS))
    allowed_origins: list[str] = Field(default_factory=_default_allowed_origins)
    log_level: LogLevel = "INFO"
    # The built frontend (``frontend/dist``). Unset in development: Vite serves it.
    static_dir: Path | None = None
    # M01 D15: ``fake`` serves every provider with the scripted fake adapter (CI, E2E).
    # Real provider calls need ``litellm`` and a configured key.
    llm_adapter: Literal["litellm", "fake"] = "litellm"
    # REA-86: a fake stream fixture (``tests/fixtures/llm_streams`` format) that
    # fake mode plays per session before the demo answer. Browser E2E only;
    # allowed only with ``llm_adapter = "fake"``.
    fake_script: Path | None = None
    # M01 D11: the model for all three profiles of an OpenAI session.
    openai_model: str = Field(default="gpt-5.4-mini", min_length=1)
    # M01-T03: optional provider keys from ``.env``. A key entered in the UI
    # (memory only) takes precedence; see ``app.settings.credentials``.
    openai_api_key: SecretStr | None = None
    baseten_api_key: SecretStr | None = None
    # M01 D11: the model for all three profiles of a Baseten session. ``None``
    # (only possible in code) means not configured: session creation answers 409.
    baseten_model: str | None = Field(default=DEFAULT_BASETEN_MODEL, min_length=1)
    # M03 D8: a model's input window when LiteLLM's local model map has none
    # (``max_input_tokens``). Used only then; unset and unknown to the map gives
    # ``context_window_unknown``.
    openai_max_input_tokens: int | None = Field(default=None, ge=1)
    baseten_max_input_tokens: int | None = Field(default=None, ge=1)

    def model_for(self, provider: str) -> str | None:
        """The configured model of a provider; ``None`` when it has none."""
        if provider == "openai":
            return self.openai_model
        if provider == "baseten":
            return self.baseten_model
        raise ValueError(f"unknown provider {provider!r}")

    def max_input_tokens_for(self, provider: str) -> int | None:
        """``APP_<PROVIDER>_MAX_INPUT_TOKENS`` of a provider; ``None`` when unset."""
        if provider == "openai":
            return self.openai_max_input_tokens
        if provider == "baseten":
            return self.baseten_max_input_tokens
        raise ValueError(f"unknown provider {provider!r}")

    @field_validator("openai_max_input_tokens", "baseten_max_input_tokens", mode="before")
    @classmethod
    def _blank_window_is_unset(cls, value: object) -> object:
        # Compose passes an empty ``.env`` placeholder on as "".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("fake_script", mode="before")
    @classmethod
    def _blank_script_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _fake_script_needs_fake_mode(self) -> Self:
        # A script must never stand in for a real provider.
        if self.fake_script is not None and self.llm_adapter != "fake":
            raise ValueError("APP_FAKE_SCRIPT is only allowed with APP_LLM_ADAPTER=fake")
        return self

    @field_validator("openai_api_key", "baseten_api_key", mode="before")
    @classmethod
    def _blank_is_unset_and_a_key_has_the_key_format(
        cls, value: object, info: ValidationInfo
    ) -> object:
        """``.env.example`` has empty placeholders, and Compose passes them on as ``""``.

        Any other key must have the D14 format, as a UI key must (REA-116). It is
        refused, never trimmed. The message names the variable, never the value;
        ``hide_input_in_errors`` keeps the value out of the error text.
        """
        text = value.get_secret_value() if isinstance(value, SecretStr) else value
        if not isinstance(text, str):
            return value
        if not text.strip():
            return None
        if not is_valid_api_key(text):
            variable = f"APP_{str(info.field_name).upper()}"
            raise ValueError(
                f"{variable} must be {API_KEY_FORMAT_RULE}. Check it for a line break, "
                "a space or another invisible character left over from copying."
            )
        return value

    @field_validator("baseten_model", mode="before")
    @classmethod
    def _blank_is_default(cls, value: object) -> object:
        """An empty ``APP_BASETEN_MODEL`` (the ``.env.example`` placeholder) means
        the default model, as an unset one does."""
        if isinstance(value, str) and not value.strip():
            return DEFAULT_BASETEN_MODEL
        return value

    @field_validator("allowed_hosts", "allowed_origins")
    @classmethod
    def _no_wildcards(cls, values: list[str]) -> list[str]:
        """D7: every allowed host and origin is listed explicitly."""
        for value in values:
            if "*" in value:
                raise ValueError(f"wildcard not allowed: {value!r}")
        return values

    @field_validator("allowed_origins")
    @classmethod
    def _no_null_origin(cls, values: list[str]) -> list[str]:
        """Sandboxed frames and file pages send ``Origin: null``; it is never trusted."""
        if any(value.strip().lower() == "null" for value in values):
            raise ValueError("the null origin is never allowed")
        return values


@lru_cache
def get_settings() -> Settings:
    """Settings from the process environment, built once per process.

    Raises ``pydantic.ValidationError`` when the environment is invalid, so a
    misconfigured app fails at startup instead of on the first request.
    """
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
