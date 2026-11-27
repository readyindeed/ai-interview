"""Application settings, read from ``APP_*`` environment variables."""

from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, SecretStr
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


@lru_cache
def get_settings() -> Settings:
    """Settings from the process environment, built once per process.

    Raises ``pydantic.ValidationError`` when the environment is invalid, so a
    misconfigured app fails at startup instead of on the first request.
    """
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
