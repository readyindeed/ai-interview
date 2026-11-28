"""Origin allowlist and CSRF policy (D7).

1. A request that carries an ``Origin`` not in the allowlist gets 403
   ``forbidden_origin``, whatever its method. ``Origin: null`` is never allowed.
2. Any method other than GET, HEAD and OPTIONS also needs an allowed ``Origin``
   that is present, ``X-App-Request: 1``, and ``Content-Type: application/json``
   when there is a body; otherwise 403 ``csrf_rejected``.
3. Safe methods without ``Origin`` pass (direct navigation, curl, healthchecks).

Why all three for mutations: a cross-site page can send a POST without asking
the browser first ("simple request"), but only with a form content type such
as ``text/plain`` and without custom headers. Requiring JSON *and* a custom
header forces a CORS preflight, which fails because the app sends no CORS
headers. The Origin check covers browsers that would let such a request
through anyway. There is no CORSMiddleware: cross-origin reads stay blocked by
the browser's same-origin policy.
"""

from collections.abc import Iterable

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.security.rejection import reject

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
APP_REQUEST_HEADER = "X-App-Request"
JSON_MEDIA_TYPE = "application/json"


def _has_body(headers: Headers) -> bool:
    if "transfer-encoding" in headers:
        return True
    return headers.get("content-length", "0").strip() != "0"


def _is_json(headers: Headers) -> bool:
    values = headers.getlist("content-type")
    if len(values) != 1:
        return False
    media_type = values[0].split(";", 1)[0].strip().lower()
    return media_type == JSON_MEDIA_TYPE


def csrf_failure(headers: Headers) -> str | None:
    """The reason a non-safe request fails the CSRF policy, or ``None``.

    The ``Origin`` value itself has already been checked against the allowlist.
    """
    if "origin" not in headers:
        return "origin_missing"
    if headers.getlist(APP_REQUEST_HEADER) != ["1"]:
        return "app_request_header_missing"
    if _has_body(headers) and not _is_json(headers):
        return "content_type_not_json"
    return None


class OriginMiddleware:
    """Enforces the Origin allowlist on every HTTP request and the CSRF policy on mutations."""

    def __init__(self, app: ASGIApp, *, allowed_origins: Iterable[str]) -> None:
        self.app = app
        self.allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        origins = headers.getlist("origin")
        if origins and (len(origins) != 1 or origins[0] not in self.allowed_origins):
            await reject(
                scope,
                receive,
                send,
                status_code=403,
                code="forbidden_origin",
                message="Origin not allowed.",
                reason="origin_not_allowed",
            )
            return

        if scope["method"] not in SAFE_METHODS:
            reason = csrf_failure(headers)
            if reason is not None:
                await reject(
                    scope,
                    receive,
                    send,
                    status_code=403,
                    code="csrf_rejected",
                    message="Request rejected by the CSRF policy.",
                    reason=reason,
                )
                return

        await self.app(scope, receive, send)
