"""Structured logging: one format for structlog and stdlib loggers, secrets redacted.

``configure_logging`` is called by the app factory. structlog loggers hand their
event dicts to stdlib ``logging``; one ``ProcessorFormatter`` then renders both
structlog events and foreign stdlib records (uvicorn, SQLAlchemy, Alembic), so
redaction and rendering happen in exactly one place.
"""

import logging
import re
import sys
import threading
from collections.abc import Iterable, Mapping
from typing import Any, TextIO
from urllib.parse import unquote, urlsplit

import structlog
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError
from structlog.typing import EventDict, Processor, WrappedLogger

from app.config import Settings

REDACTED = "[REDACTED]"

# Event dict keys (at any depth) whose values are never logged. Matched anywhere
# in the key, case-insensitively. M01-T03 adds ``baseten`` (provider key names).
SENSITIVE_KEY_PATTERN = re.compile(
    r"authorization|cookie|api_key|apikey|password|secret|token|database_url|baseten",
    re.IGNORECASE,
)

# OpenAI-style keys (``sk-...``, ``sk-proj-...``) in any string, loaded or not (M01-T03).
_SK_KEY_PATTERN = re.compile(r"sk-[A-Za-z0-9_-]{16,}")

# ``scheme://user:password@`` -> ``scheme://user:***@``. The password stops at the
# first ``@`` or whitespace; a URL without ``user:...@`` is left alone.
_URL_PASSWORD_PATTERN = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://[^\s:/@]*:)[^\s@]*@")

# stdlib loggers that must render through our formatter instead of their own handlers.
_ROUTED_LOGGERS = ("uvicorn", "uvicorn.error", "sqlalchemy", "alembic")
_QUIET_LOGGERS = ("sqlalchemy", "httpx", "httpcore")
_ACCESS_LOGGER = "uvicorn.access"
# Loggers that install their own handlers when their library is imported, which
# can happen after ``configure_logging`` (LiteLLM is imported lazily).
LIBRARY_LOGGERS = ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy")

_HANDLER_NAME = "app.observability"


class KnownSecrets:
    """Every secret value the process has loaded, so the log processor can remove it.

    M00 D9 masked only key names and URL passwords; a secret quoted as plain
    text in an exception message stayed in the log (REA-108). Each loaded
    secret is now registered under a slot name (``env:openai``,
    ``memory:...:openai``, ``database:url``, ...). A slot holds one value
    (``put``) or several forms of one secret (``put_all``); putting ``None``, an
    empty string or no values empties it. A value in two slots stays until both
    are gone.

    Exact values only: this does not detect secrets the app never loaded.
    Writers take a lock; the processor reads an immutable snapshot, so logging
    never waits on it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: dict[str, frozenset[str]] = {}
        # Longest first: the database URL contains its password, and replacing
        # the password first would leave the rest of the URL behind.
        self._ordered: tuple[str, ...] = ()

    def put(self, slot: str, value: str | None) -> None:
        self.put_all(slot, [value] if value else [])

    def put_all(self, slot: str, values: Iterable[str]) -> None:
        kept = frozenset(value for value in values if value)
        with self._lock:
            if kept:
                self._slots[slot] = kept
            else:
                self._slots.pop(slot, None)
            every = set().union(*self._slots.values())
            self._ordered = tuple(sorted(every, key=len, reverse=True))

    def clear(self) -> None:
        with self._lock:
            self._slots.clear()
            self._ordered = ()

    def values(self) -> set[str]:
        return set(self._ordered)

    def scrub(self, text: str) -> str:
        for secret in self._ordered:
            if secret in text:
                text = text.replace(secret, REDACTED)
        return text


# One registry per process, like the logging configuration itself.
known_secrets = KnownSecrets()


def _query_values(query: str, name: str) -> list[str]:
    """The raw (still encoded) values of ``name`` in a query string."""
    prefix = f"{name}="
    return [item[len(prefix) :] for item in query.split("&") if item.startswith(prefix)]


def _database_passwords(url: str) -> set[str]:
    """Every form of the database password a log line could contain.

    The password can sit in ``user:password@`` or in ``?password=`` (asyncpg
    accepts both). For each, three forms:

    * as written in the URL;
    * as the connection layer decodes it: SQLAlchemy's ``make_url`` gives the
      driver this value (in the query string it turns ``+`` into a space);
    * plainly percent-decoded (``unquote``), which other code may print.
    """
    try:
        parsed = make_url(url)
        written = urlsplit(url).password
    except ArgumentError, ValueError:
        return set()
    forms = [written] if written else []
    forms += _query_values(urlsplit(url).query, "password")
    forms += [unquote(form) for form in forms]
    if parsed.password is not None:
        forms.append(str(parsed.password))
    query_password = parsed.query.get("password")
    if query_password is not None:
        forms += [query_password] if isinstance(query_password, str) else list(query_password)
    return {form for form in forms if form}


def register_settings_secrets(settings: Settings) -> None:
    """Registers the secrets that come from settings: the database URL, every
    form of its password (see ``_database_passwords``) and the env provider keys.

    Called again for a new app, it replaces the earlier settings' entries.
    """
    url = settings.database_url.get_secret_value()
    known_secrets.put("database:url", url)
    known_secrets.put_all("database:password", _database_passwords(url))
    for provider, key in (
        ("openai", settings.openai_api_key),
        ("baseten", settings.baseten_api_key),
    ):
        known_secrets.put(f"env:{provider}", key.get_secret_value() if key else None)


def _mask_text(text: str) -> str:
    text = known_secrets.scrub(text)
    text = _SK_KEY_PATTERN.sub(REDACTED, text)
    return _URL_PASSWORD_PATTERN.sub(r"\1***@", text)


def mask_text(text: str) -> str:
    """Loaded secrets, ``sk-`` keys and URL passwords removed from ``text``."""
    return _mask_text(text)


def redact_value(value: Any, *, keep_scalars_under_sensitive_keys: bool = False) -> Any:
    """``value`` with sensitive keys masked at any depth and every string masked.

    The log processor uses the default. Debug traces (REA-46, decision S3) pass
    ``keep_scalars_under_sensitive_keys=True``: a number, bool or ``None`` under
    a key such as ``max_output_tokens`` cannot hold a secret, so it stays
    readable; a string or container under such a key is still masked.
    """
    if isinstance(value, str):
        return _mask_text(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, Mapping):
        return {
            key: _sensitive(item, keep_scalars_under_sensitive_keys)
            if isinstance(key, str) and SENSITIVE_KEY_PATTERN.search(key)
            else redact_value(
                item, keep_scalars_under_sensitive_keys=keep_scalars_under_sensitive_keys
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [
            redact_value(item, keep_scalars_under_sensitive_keys=keep_scalars_under_sensitive_keys)
            for item in value
        ]
    # Renderers would fall back to repr() anyway; doing it here lets the masks see it.
    return _mask_text(repr(value))


def _sensitive(value: Any, keep_scalars: bool) -> Any:
    if keep_scalars and (value is None or isinstance(value, bool | int | float)):
        return value
    return REDACTED


def _redact_value(value: Any) -> Any:
    return redact_value(value)


def redact_secrets(_logger: WrappedLogger, _method_name: str, event_dict: EventDict) -> EventDict:
    """Processor: masks sensitive keys, loaded secrets, ``sk-`` keys and URL passwords.

    It runs after ``format_exc_info``, so formatted tracebacks are covered too.
    """
    redacted: EventDict = _redact_value(event_dict)
    return redacted


def _shared_processors() -> list[Processor]:
    """Applied to structlog events and foreign stdlib records alike, before rendering."""
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]


def _renderer(settings: Settings) -> Processor:
    if settings.env == "development":
        # Tracebacks are already plain strings here; the default (rich) formatter
        # would warn about that.
        return structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)
    return structlog.processors.JSONRenderer()


def _formatter(settings: Settings) -> structlog.stdlib.ProcessorFormatter:
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_shared_processors(),
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            redact_secrets,
            _renderer(settings),
        ],
    )


def route_library_loggers() -> None:
    """Sends ``LIBRARY_LOGGERS`` through our handler only, at WARNING and above.

    LiteLLM adds its own ``StreamHandler`` to these loggers at import time. A
    record then went out twice: redacted through the root logger, and unredacted
    through LiteLLM's handler. Removing that handler leaves one output with one
    redaction step. Called by ``configure_logging`` and again by the module that
    imports LiteLLM, right after the import (it is imported lazily, so usually
    after logging is configured).

    WARNING even when ``APP_LOG_LEVEL=DEBUG``: LiteLLM's debug and info lines can
    contain request payloads, which carry interview text.
    """
    for name in LIBRARY_LOGGERS:
        library = logging.getLogger(name)
        library.handlers.clear()
        library.setLevel(logging.WARNING)
        library.propagate = True


def configure_logging(settings: Settings, *, stream: TextIO | None = None) -> None:
    """Sets up structlog and stdlib logging. Safe to call again (tests do).

    Output goes to stdout only (D9); ``stream`` exists for tests. Handlers that
    others installed on the root logger (pytest's ``caplog``) are kept.
    """
    structlog.configure(
        processors=[
            *_shared_processors(),
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(_formatter(settings))

    root = logging.getLogger()
    for existing in [h for h in root.handlers if h.get_name() == _HANDLER_NAME]:
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(settings.log_level)

    for name in _ROUTED_LOGGERS:
        routed = logging.getLogger(name)
        routed.handlers.clear()
        routed.setLevel(logging.NOTSET)  # follow the root level from settings
        routed.propagate = True
    # Warnings only: SQL statements and parameters can carry interview data, and
    # httpx/httpcore request lines carry full URLs with query strings.
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    route_library_loggers()

    # http_request replaces the access log, which would print query strings.
    access = logging.getLogger(_ACCESS_LOGGER)
    access.handlers.clear()
    access.propagate = False
    access.disabled = True
