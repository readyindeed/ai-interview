import ipaddress
import os
import socket
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings, get_settings

# A recognisable fake secret: it must never appear in reprs, logs or responses.
SENTINEL_SECRET = "SENTINEL-db-secret-7f3a"  # noqa: S105  # not a real credential
SENTINEL_DATABASE_URL = f"postgresql+asyncpg://user:{SENTINEL_SECRET}@db:5432/app"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's shell (APP_* variables) out of every test."""
    for name in list(os.environ):
        if name.startswith("APP_"):
            monkeypatch.delenv(name)
    get_settings.cache_clear()


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Run the app's lifespan and yield a client for it.

    ``ASGITransport`` does not run the lifespan itself, so it is entered here.
    ``raise_app_exceptions=False`` lets tests see the 500 response that a real
    server would send, instead of the re-raised exception.
    """
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            yield c


# --- Network isolation (M00 Technical Decisions, D13) -----------------------


class OutboundConnectionBlocked(RuntimeError):
    """Raised by ``no_outbound`` for a non-loopback destination.

    Deliberately not an ``OSError``, so code under test cannot mistake it for an
    ordinary network failure and quietly try the next address.
    """


def _is_loopback_destination(family: int, address: Any) -> bool:
    if family == getattr(socket, "AF_UNIX", None):
        return True  # a local socket file, not a network destination
    if not isinstance(address, tuple) or not address or not isinstance(address[0], str):
        return False
    host = address[0]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # any other host name: never resolved, always blocked
        return False


@dataclass
class OutboundGuard:
    """What ``no_outbound`` blocked during one test.

    A blocked attempt fails the test at teardown even if the code under test
    caught the exception. A test that provokes one on purpose clears ``blocked``.
    """

    blocked: list[Any] = field(default_factory=list)

    def assert_no_blocked_attempts(self) -> None:
        if self.blocked:
            pytest.fail(f"outbound connection attempted: {self.blocked!r}", pytrace=False)


@pytest.fixture
def no_outbound(monkeypatch: pytest.MonkeyPatch) -> Iterator[OutboundGuard]:
    """Fail on any socket connection to a non-loopback destination.

    Patches ``socket.socket.connect`` and ``connect_ex``, which also covers
    asyncio and httpx. It is a regression check, not a sandbox: C extensions
    that open their own sockets, DNS lookups and UDP ``sendto`` are not seen.
    Every loopback address and port is allowed, so a database on 127.0.0.1
    is not blocked; unit tests must not need one (they are documented as DB-free).
    """
    guard = OutboundGuard()
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def check(sock: socket.socket, address: Any) -> None:
        if not _is_loopback_destination(sock.family, address):
            guard.blocked.append(address)
            raise OutboundConnectionBlocked(f"blocked outbound connection to {address!r}")

    def connect(sock: socket.socket, address: Any) -> None:
        check(sock, address)
        real_connect(sock, address)

    def connect_ex(sock: socket.socket, address: Any) -> int:
        check(sock, address)
        return real_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    yield guard
    guard.assert_no_blocked_attempts()
