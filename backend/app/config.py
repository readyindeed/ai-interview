"""Application settings, read from ``APP_*`` environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["production", "development"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost")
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

    model_config = SettingsConfigDict(env_prefix="APP_", extra="ignore", frozen=True)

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
    # M01 D11: the model for all three profiles of an OpenAI session.
    openai_model: str = Field(default="gpt-5.4-mini", min_length=1)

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
