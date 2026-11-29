"""Loaded secrets are scrubbed from every log value, exception text included (REA-108, REA-51).

M00 D9 masked only sensitive key names and URL passwords. A secret quoted as
plain text in an exception message stayed in the log. The app now registers
every secret it loads (the database URL and its bare password, env provider
keys, keys entered in the UI) in ``known_secrets``; the log processor replaces
each exact value, wherever it appears. All values here are synthetic.
"""

import io
import json
import logging
from collections.abc import Iterator

import pytest
import structlog

from app.config import Settings
from app.observability.logging import (
    REDACTED,
    configure_logging,
    known_secrets,
    redact_secrets,
    register_settings_secrets,
)

DB_PASSWORD = "SENTINEL-dbpass-4b1d"  # noqa: S105  # synthetic
DB_URL = f"postgresql+asyncpg://interview:{DB_PASSWORD}@db:5432/interview"
OPENAI_ENV_KEY = "sk-env-SENTINEL-openai-000000000000"
BASETEN_ENV_KEY = "SENTINEL-baseten-env-key-1111111111"
MEMORY_KEY = "SENTINEL-memory-key-2222222222222222"


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    known_secrets.clear()
    yield
    known_secrets.clear()


def _settings() -> Settings:
    return Settings(
        database_url=DB_URL,  # type: ignore[arg-type]
        openai_api_key=OPENAI_ENV_KEY,  # type: ignore[arg-type]
        baseten_api_key=BASETEN_ENV_KEY,  # type: ignore[arg-type]
    )


def _all_secrets() -> list[str]:
    return [DB_URL, DB_PASSWORD, OPENAI_ENV_KEY, BASETEN_ENV_KEY, MEMORY_KEY]


def _register_everything() -> None:
    register_settings_secrets(_settings())
    known_secrets.put("memory:openai", MEMORY_KEY)


def _capture(settings: Settings) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    return stream


# --- The registry ------------------------------------------------------------------


def test_settings_register_the_database_url_its_password_and_the_env_keys() -> None:
    register_settings_secrets(_settings())
    assert known_secrets.values() == {DB_URL, DB_PASSWORD, OPENAI_ENV_KEY, BASETEN_ENV_KEY}


def test_a_slot_set_to_none_or_empty_is_removed() -> None:
    known_secrets.put("memory:openai", MEMORY_KEY)
    known_secrets.put("memory:openai", None)
    assert known_secrets.values() == set()
    known_secrets.put("memory:openai", "")
    assert known_secrets.values() == set()


def test_the_same_value_in_two_slots_stays_until_both_are_gone() -> None:
    known_secrets.put("env:openai", MEMORY_KEY)
    known_secrets.put("memory:openai", MEMORY_KEY)
    known_secrets.put("memory:openai", None)
    assert known_secrets.values() == {MEMORY_KEY}


def test_a_password_in_the_query_string_or_url_encoded_is_registered() -> None:
    """asyncpg also accepts ``?password=``; drivers may print the decoded form."""
    url = "postgresql+asyncpg://u@db/app?password=SENTINEL%2Dq%40pw&sslmode=disable"
    register_settings_secrets(Settings(database_url=url))  # type: ignore[arg-type]
    assert {url, "SENTINEL%2Dq%40pw", "SENTINEL-q@pw"} <= known_secrets.values()


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://u@db/app?password=SENTINEL+space+pw",
        "postgresql+asyncpg://u:SENTINEL+plus%2Bpw@db/app",
        "postgresql+asyncpg://u@db/app?sslmode=disable&password=SENTINEL%20q+pw%2B",
    ],
)
def test_every_form_the_connection_layer_uses_is_registered(url: str) -> None:
    """The password the driver receives is the one SQLAlchemy decodes; the written form stays too.

    SQLAlchemy decodes ``+`` in the query string as a space; ``unquote`` does not.
    """
    from sqlalchemy import make_url

    register_settings_secrets(Settings(database_url=url))  # type: ignore[arg-type]
    parsed = make_url(url)
    used = parsed.password if parsed.password is not None else parsed.query["password"]
    assert isinstance(used, str)
    assert used in known_secrets.values()
    written = url.split(":", 2)[2].split("@")[0] if parsed.password else url.split("password=")[1]
    assert written in known_secrets.values()
    result = redact_secrets(None, "info", {"event": f"auth failed for password {used}"})
    assert used not in result["event"]


def test_a_database_url_without_a_password_registers_only_the_url() -> None:
    register_settings_secrets(Settings(database_url="postgresql+asyncpg://u@db/app"))  # type: ignore[arg-type]
    assert known_secrets.values() == {"postgresql+asyncpg://u@db/app"}


# --- The processor ---------------------------------------------------------------------


@pytest.mark.parametrize("secret", _all_secrets())
def test_each_loaded_secret_is_scrubbed_from_any_string(secret: str) -> None:
    _register_everything()
    event = {
        "event": f"connect failed with password {secret}",
        "nested": {"items": [f"value={secret};", (1, secret)]},
    }
    result = redact_secrets(None, "info", event)
    assert secret not in json.dumps(result)
    assert REDACTED in result["event"]


def test_longer_secrets_are_replaced_first() -> None:
    """The URL contains the password: replacing the password first would leave the URL's rest."""
    _register_everything()
    result = redact_secrets(None, "info", {"event": f"url={DB_URL}"})
    assert result["event"] == f"url={REDACTED}"


def test_sk_style_strings_are_masked_even_when_not_loaded() -> None:
    result = redact_secrets(None, "info", {"event": "key sk-proj-abcdEFGH1234_-xyz0 rejected"})
    assert result["event"] == f"key {REDACTED} rejected"
    short = redact_secrets(None, "info", {"event": "task-sk-short"})
    assert short["event"] == "task-sk-short", "fewer than 16 characters after sk- is not a key"


def test_baseten_named_fields_are_redacted() -> None:
    result = redact_secrets(
        None, "info", {"event": "x", "BASETEN": "v", "my_baseten_cfg": {"a": 1}}
    )
    assert result["BASETEN"] == REDACTED
    assert result["my_baseten_cfg"] == REDACTED


# --- Through the real logging pipeline -------------------------------------------------


def _raise_chained(secret: str) -> None:
    try:
        raise ConnectionError(f"inner: password {secret} rejected")
    except ConnectionError as inner:
        raise RuntimeError(f"outer: could not use {secret}") from inner


@pytest.mark.parametrize("env", ["production", "development"])
@pytest.mark.parametrize("secret", _all_secrets())
def test_no_loaded_secret_survives_in_exception_text(env: str, secret: str) -> None:
    """Plain message, formatted traceback and a chained exception, via structlog and stdlib."""
    settings = _settings().model_copy(update={"env": env, "log_level": "DEBUG"})
    stream = _capture(settings)
    _register_everything()

    try:
        _raise_chained(secret)
    except RuntimeError:
        structlog.stdlib.get_logger("app.test").exception("call_failed", detail=secret)
        logging.getLogger("app.test.stdlib").exception("stdlib failure with %s", secret)

    output = stream.getvalue()
    assert "RuntimeError" in output and "ConnectionError" in output, "the traceback is logged"
    assert "The above exception was the direct cause" in output, "the chain is logged"
    assert secret not in output


def test_a_deleted_memory_key_is_no_longer_scrubbed() -> None:
    """The registry follows the store: a removed key is no longer a known secret."""
    known_secrets.put("memory:openai", MEMORY_KEY)
    known_secrets.put("memory:openai", None)
    result = redact_secrets(None, "info", {"event": f"text {MEMORY_KEY}"})
    assert MEMORY_KEY in result["event"]
