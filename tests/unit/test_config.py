import importlib
import sys

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings
from tests.conftest import SENTINEL_DATABASE_URL, SENTINEL_SECRET


def test_defaults_are_production_and_loopback_only(settings: Settings) -> None:
    assert settings.env == "production"
    assert settings.log_level == "INFO"
    assert settings.allowed_hosts == ["127.0.0.1", "localhost"]
    assert settings.allowed_origins == ["http://127.0.0.1:8000", "http://localhost:8000"]


def test_development_adds_vite_origins() -> None:
    settings = Settings(env="development", database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]
    assert settings.allowed_origins == [
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]


def test_explicit_origins_override_the_default() -> None:
    settings = Settings(
        env="development",
        database_url=SENTINEL_DATABASE_URL,  # type: ignore[arg-type]
        allowed_origins=["http://127.0.0.1:9000"],
    )
    assert settings.allowed_origins == ["http://127.0.0.1:9000"]


def test_database_url_is_hidden_in_repr_and_dumps(settings: Settings) -> None:
    assert SENTINEL_SECRET not in repr(settings)
    assert SENTINEL_SECRET not in str(settings)
    assert SENTINEL_SECRET not in str(settings.model_dump())
    assert SENTINEL_SECRET not in settings.model_dump_json()
    assert settings.database_url.get_secret_value() == SENTINEL_DATABASE_URL


def test_invalid_env_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(env="staging", database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]


def test_validation_error_does_not_echo_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    monkeypatch.setenv("APP_ENV", "staging")
    with pytest.raises(ValidationError) as excinfo:
        get_settings()
    assert SENTINEL_SECRET not in str(excinfo.value)


def test_settings_are_read_from_app_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("APP_LOG_LEVEL", "DEBUG")
    settings = get_settings()
    assert settings.env == "development"
    assert settings.log_level == "DEBUG"
    assert get_settings() is settings  # cached


@pytest.mark.parametrize(
    "environment",
    [
        pytest.param({}, id="missing-database-url"),
        pytest.param(
            {"APP_DATABASE_URL": SENTINEL_DATABASE_URL, "APP_ENV": "staging"}, id="bad-env"
        ),
    ],
)
def test_entry_point_fails_fast_on_invalid_settings(
    monkeypatch: pytest.MonkeyPatch, environment: dict[str, str]
) -> None:
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delitem(sys.modules, "app.main", raising=False)
    with pytest.raises(ValidationError):
        importlib.import_module("app.main")
    monkeypatch.delitem(sys.modules, "app.main", raising=False)


def test_entry_point_builds_app_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    monkeypatch.delitem(sys.modules, "app.main", raising=False)
    main = importlib.import_module("app.main")
    assert main.app.state.settings.env == "production"
    monkeypatch.delitem(sys.modules, "app.main", raising=False)


@pytest.mark.parametrize(
    "hosts",
    [["*"], ["127.0.0.1", "*"], ["*.localhost"], ["local*"]],
)
def test_wildcard_hosts_are_rejected(hosts: list[str]) -> None:
    with pytest.raises(ValidationError, match="wildcard"):
        Settings(database_url=SENTINEL_DATABASE_URL, allowed_hosts=hosts)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "origins",
    [["*"], ["http://127.0.0.1:8000", "*"], ["http://*.localhost:5173"], ["null"], ["NULL"]],
)
def test_wildcard_and_null_origins_are_rejected(origins: list[str]) -> None:
    with pytest.raises(ValidationError, match=r"wildcard|null"):
        Settings(database_url=SENTINEL_DATABASE_URL, allowed_origins=origins)  # type: ignore[arg-type]


def test_wildcard_from_the_environment_fails_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    monkeypatch.setenv("APP_ALLOWED_ORIGINS", '["*"]')
    with pytest.raises(ValidationError):
        get_settings()


# --- Provider keys and models (M01-T03) -------------------------------------------

PROVIDER_KEY = "SENTINEL-provider-key-0123456789abcdef"


def test_provider_keys_are_read_from_the_environment_and_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    monkeypatch.setenv("APP_OPENAI_API_KEY", PROVIDER_KEY)
    monkeypatch.setenv("APP_BASETEN_API_KEY", PROVIDER_KEY + "-b")
    monkeypatch.setenv("APP_BASETEN_MODEL", "org/model-x")
    settings = get_settings()
    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == PROVIDER_KEY
    assert settings.baseten_api_key is not None
    assert settings.baseten_model == "org/model-x"
    for text in (repr(settings), str(settings.model_dump()), settings.model_dump_json()):
        assert PROVIDER_KEY not in text


def test_provider_keys_default_to_unset_and_baseten_has_its_approved_model(
    settings: Settings,
) -> None:
    assert settings.openai_api_key is None
    assert settings.baseten_api_key is None
    # REA-39 recommendation, approved on 2026-11-30 (REA-76).
    assert settings.baseten_model == "deepseek-ai/DeepSeek-V4.1-Flash-1017"


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_placeholders_from_env_example_mean_unset(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Compose passes ``APP_OPENAI_API_KEY=`` from ``.env`` as an empty string."""
    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    for name in ("APP_OPENAI_API_KEY", "APP_BASETEN_API_KEY", "APP_BASETEN_MODEL"):
        monkeypatch.setenv(name, value)
    settings = get_settings()
    assert settings.openai_api_key is None
    assert settings.baseten_api_key is None
    assert settings.baseten_model == "deepseek-ai/DeepSeek-V4.1-Flash-1017"  # blank = default


def test_validation_error_does_not_echo_a_provider_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    monkeypatch.setenv("APP_OPENAI_API_KEY", PROVIDER_KEY)
    monkeypatch.setenv("APP_LLM_ADAPTER", "nonsense")
    with pytest.raises(ValidationError) as excinfo:
        get_settings()
    assert PROVIDER_KEY not in str(excinfo.value)


# --- APP_FAKE_SCRIPT (REA-86) --------------------------------------------------------


def test_fake_script_is_unset_by_default(settings: Settings) -> None:
    assert settings.fake_script is None


def test_fake_script_is_accepted_in_fake_mode() -> None:
    settings = Settings(
        database_url=SENTINEL_DATABASE_URL,  # type: ignore[arg-type]
        llm_adapter="fake",
        fake_script="/fixtures/e2e_session.yaml",  # type: ignore[arg-type]
    )
    assert str(settings.fake_script).replace("\\", "/") == "/fixtures/e2e_session.yaml"


def test_fake_script_needs_fake_mode() -> None:
    """A script must never stand in for a real provider: with litellm it is a
    startup error, not a silently ignored setting."""
    with pytest.raises(ValidationError, match="APP_FAKE_SCRIPT"):
        Settings(
            database_url=SENTINEL_DATABASE_URL,  # type: ignore[arg-type]
            fake_script="/fixtures/e2e_session.yaml",  # type: ignore[arg-type]
        )


def test_a_blank_fake_script_means_unset() -> None:
    # Compose passes an unset variable on as "".
    settings = Settings(database_url=SENTINEL_DATABASE_URL, fake_script="")  # type: ignore[arg-type]
    assert settings.fake_script is None
