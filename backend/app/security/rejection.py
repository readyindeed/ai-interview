"""One way to refuse a request: log ``security_rejected`` and answer with the D6 error body."""

import structlog
from starlette.datastructures import Headers
from starlette.types import Receive, Scope, Send

from app.api.errors import error_response

logger = structlog.stdlib.get_logger(__name__)

# Host and Origin are attacker-controlled; they are logged, but never at any length.
MAX_LOGGED_HEADER_LENGTH = 200


def _for_log(value: str | None) -> str | None:
    if value is None:
        return None
    return value[:MAX_LOGGED_HEADER_LENGTH]


async def reject(
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    status_code: int,
    code: str,
    message: str,
    reason: str,
) -> None:
    """Send the error response. Only the Host and Origin header values are logged."""
    headers = Headers(scope=scope)
    logger.warning(
        "security_rejected",
        code=code,
        reason=reason,
        method=scope["method"],
        path=scope["path"],
        host=_for_log(headers.get("host")),
        origin=_for_log(headers.get("origin")),
    )
    await error_response(status_code, code, message)(scope, receive, send)
