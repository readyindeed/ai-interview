"""Request correlation: one ``request_id`` per HTTP request, bound for all its log lines."""

import re
import time
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import error_response

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{1,64}")

logger = structlog.stdlib.get_logger(__name__)


def request_id_from(headers: Headers) -> str:
    """The incoming ID when it is safe to log and echo, otherwise a new one."""
    incoming = headers.get(REQUEST_ID_HEADER)
    if incoming is not None and _VALID_REQUEST_ID.fullmatch(incoming):
        return incoming
    return uuid.uuid4().hex


class RequestIdMiddleware:
    """Pure ASGI middleware. Only ``SecurityHeadersMiddleware`` wraps it; every
    other middleware runs inside it, so their log lines carry ``request_id``.

    Binds ``request_id`` to structlog's context, sets the response header and
    emits one ``http_request`` event. An unhandled exception is logged here,
    with the id, and answered with the generic 500 body, so it never reaches
    the server's own (uncorrelated) traceback logging.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = request_id_from(Headers(scope=scope))
        tokens = structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            try:
                await self.app(scope, receive, send_with_request_id)
            except Exception:
                logger.exception("unhandled_exception")
                if status is not None:
                    raise  # the response has started; only the server can end it
                await error_response(500, "internal_error", "Internal server error.")(
                    scope, receive, send_with_request_id
                )
        finally:
            # Also on errors and cancellation: status is None if no response started.
            logger.info(
                "http_request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            structlog.contextvars.reset_contextvars(**tokens)
