"""Structured logging: one format for structlog and stdlib loggers, secrets redacted.

``configure_logging`` is called by the app factory. structlog loggers hand their
event dicts to stdlib ``logging``; one ``ProcessorFormatter`` then renders both
structlog events and foreign stdlib records (uvicorn, SQLAlchemy, Alembic), so
redaction and rendering happen in exactly one place.
"""

import logging
import re
import sys
from collections.abc import Mapping
from typing import Any, TextIO

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

from app.config import Settings

REDACTED = "[REDACTED]"

# Event dict keys (at any depth) whose values are never logged. Matched anywhere
# in the key, case-insensitively. M01 extends this for provider key names.
SENSITIVE_KEY_PATTERN = re.compile(
    r"authorization|cookie|api_key|apikey|password|secret|token|database_url",
    re.IGNORECASE,
)

# ``scheme://user:password@`` -> ``scheme://user:***@``. The password stops at the
# first ``@`` or whitespace; a URL without ``user:...@`` is left alone.
_URL_PASSWORD_PATTERN = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://[^\s:/@]*:)[^\s@]*@")

# stdlib loggers that must render through our formatter instead of their own handlers.
_ROUTED_LOGGERS = ("uvicorn", "uvicorn.error", "sqlalchemy", "alembic")
_QUIET_LOGGERS = ("sqlalchemy", "httpx", "httpcore")
_ACCESS_LOGGER = "uvicorn.access"

_HANDLER_NAME = "app.observability"


def _mask_urls(text: str) -> str:
    return _URL_PASSWORD_PATTERN.sub(r"\1***@", text)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return _mask_urls(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, Mapping):
        return {
            key: REDACTED
            if isinstance(key, str) and SENSITIVE_KEY_PATTERN.search(key)
            else _redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [_redact_value(item) for item in value]
    # Renderers would fall back to repr() anyway; doing it here lets the URL mask see it.
    return _mask_urls(repr(value))


def redact_secrets(_logger: WrappedLogger, _method_name: str, event_dict: EventDict) -> EventDict:
    """Processor: masks sensitive keys and URL passwords in every value.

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

    # http_request replaces the access log, which would print query strings.
    access = logging.getLogger(_ACCESS_LOGGER)
    access.handlers.clear()
    access.propagate = False
    access.disabled = True
