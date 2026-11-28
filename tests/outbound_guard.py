"""The outbound connection guard behind the ``no_outbound`` fixture (D13).

Kept apart from ``tests/conftest.py`` and free of ``app`` imports, so a fresh
interpreter can install the guard *before* importing the application (see
``tests/unit/test_import_no_outbound.py``).

It is a regression check, not a sandbox. It sees connections made through
``socket.socket.connect`` / ``connect_ex`` and the asyncio event loops'
``sock_connect``. It does not see C extensions that open their own sockets,
other event loop implementations (uvloop), DNS lookups or UDP ``sendto``.
"""

import asyncio.proactor_events
import asyncio.selector_events
import ipaddress
import socket
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest


class OutboundConnectionBlocked(RuntimeError):
    """Raised by the guard for a destination that is not allowed.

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


def resolve_destinations(destinations: Iterable[tuple[str, int]]) -> frozenset[tuple[str, int]]:
    """``(host, port)`` pairs plus every address the host resolves to.

    Connections are checked after name resolution, with an IP address, so a host
    name alone would never match. Resolution happens once, when the guard is built.
    """
    allowed: set[tuple[str, int]] = set()
    for host, port in destinations:
        allowed.add((host, port))
        for *_, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            allowed.add((str(sockaddr[0]), port))
    return frozenset(allowed)


@dataclass
class OutboundGuard:
    """Blocks every destination except loopback, Unix sockets and ``allowed``.

    Blocked attempts are recorded, so a test fails at teardown even if the code
    under test caught the exception. A test that provokes one on purpose clears
    ``blocked``.
    """

    allowed: frozenset[tuple[str, int]] = frozenset()
    blocked: list[Any] = field(default_factory=list)
    _originals: list[tuple[type, str, Any]] = field(default_factory=list, repr=False)

    def is_allowed(self, family: int, address: Any) -> bool:
        if _is_loopback_destination(family, address):
            return True
        if isinstance(address, tuple) and len(address) >= 2:
            return (address[0], address[1]) in self.allowed
        return False

    def check(self, family: int, address: Any) -> None:
        if not self.is_allowed(family, address):
            self.blocked.append(address)
            raise OutboundConnectionBlocked(f"blocked outbound connection to {address!r}")

    def install(self) -> None:
        """Patch the connect entry points. Call ``uninstall`` to restore them."""
        guard = self
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex

        def connect(sock: socket.socket, address: Any) -> None:
            guard.check(sock.family, address)
            real_connect(sock, address)

        def connect_ex(sock: socket.socket, address: Any) -> int:
            guard.check(sock.family, address)
            return real_connect_ex(sock, address)

        self._patch(socket.socket, "connect", connect)
        self._patch(socket.socket, "connect_ex", connect_ex)

        # The Windows proactor loop connects with ConnectEx and never calls
        # socket.connect, so the loops' own entry point is patched as well.
        for loop_class in (
            asyncio.selector_events.BaseSelectorEventLoop,
            asyncio.proactor_events.BaseProactorEventLoop,
        ):
            self._patch(loop_class, "sock_connect", self._guarded_sock_connect(loop_class))

    def _guarded_sock_connect(self, loop_class: type) -> Callable[..., Any]:
        guard = self
        real_sock_connect = loop_class.sock_connect  # type: ignore[attr-defined]

        async def sock_connect(loop: Any, sock: socket.socket, address: Any) -> None:
            guard.check(sock.family, address)
            await real_sock_connect(loop, sock, address)

        return sock_connect

    def _patch(self, owner: type, name: str, replacement: Any) -> None:
        self._originals.append((owner, name, getattr(owner, name)))
        setattr(owner, name, replacement)

    def uninstall(self) -> None:
        while self._originals:
            owner, name, original = self._originals.pop()
            setattr(owner, name, original)

    def assert_no_blocked_attempts(self) -> None:
        if self.blocked:
            pytest.fail(f"outbound connection attempted: {self.blocked!r}", pytrace=False)


@contextmanager
def guarded(destinations: Iterable[tuple[str, int]] = ()) -> Iterator[OutboundGuard]:
    """Run a block under the guard; fail if it attempted a blocked connection.

    The ``no_outbound`` fixture uses this per test. Code outside a test function,
    such as a session fixture, uses it directly.
    """
    guard = OutboundGuard(allowed=resolve_destinations(destinations))
    guard.install()
    try:
        yield guard
    finally:
        guard.uninstall()
    guard.assert_no_blocked_attempts()


# Runs a command-line tool in a fresh interpreter with the guard installed first:
#   python -c GUARDED_MAIN <host> <port> <module> [args...]
# Exits with 3 if a blocked connection was attempted, even if the tool caught it.
GUARDED_MAIN = """
import runpy
import sys
import traceback

from tests.outbound_guard import OutboundGuard, resolve_destinations

host, port, module, *arguments = sys.argv[1:]
guard = OutboundGuard(allowed=resolve_destinations([(host, int(port))]))
guard.install()
sys.argv = [module, *arguments]
code = 0
try:
    runpy.run_module(module, run_name="__main__", alter_sys=True)
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else 1
except Exception:
    traceback.print_exc()
    code = 1
if guard.blocked:
    print("BLOCKED", guard.blocked, file=sys.stderr)
    code = 3
sys.exit(code)
"""
