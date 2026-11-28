"""Host allowlist (D7): a request must name one of the allowed hosts.

This guards against DNS rebinding: a foreign site whose domain resolves to
127.0.0.1 still sends its own name in ``Host``.

It follows the rules of Starlette's ``TrustedHostMiddleware`` (port ignored,
case-insensitive exact match) without its wildcard and ``www`` redirect
support, and answers with the D6 error body instead of plain text.
"""

from collections.abc import Iterable

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.security.rejection import reject


def host_without_port(value: str) -> str:
    """``"LocalHost:8000"`` -> ``"localhost"``, ``"[::1]:8000"`` -> ``"::1"``."""
    value = value.strip().lower()
    if value.startswith("["):  # IPv6 literal, possibly with a port
        end = value.find("]")
        return value[1:end] if end != -1 else value
    name, separator, port = value.rpartition(":")
    if separator and port.isdigit():
        return name
    return value


class HostMiddleware:
    """Rejects HTTP requests whose ``Host`` is missing, repeated or not allowed (400)."""

    def __init__(self, app: ASGIApp, *, allowed_hosts: Iterable[str]) -> None:
        self.app = app
        self.allowed_hosts = frozenset(host.lower() for host in allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        values = Headers(scope=scope).getlist("host")
        if len(values) > 1:
            reason = "host_repeated"  # ambiguous: proxies and the app may read different ones
        elif not values or not values[0].strip():
            reason = "host_missing"
        elif host_without_port(values[0]) not in self.allowed_hosts:
            reason = "host_not_allowed"
        else:
            await self.app(scope, receive, send)
            return
        await reject(
            scope,
            receive,
            send,
            status_code=400,
            code="invalid_host",
            message="Invalid host header.",
            reason=reason,
        )
