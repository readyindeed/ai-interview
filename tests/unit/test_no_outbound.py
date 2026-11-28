"""The ``no_outbound`` guard itself (D13).

It is a regression check, not a sandbox: it only sees connections made through
``socket.socket.connect`` / ``connect_ex``.
"""

import asyncio
import socket
from contextlib import suppress

import pytest

from tests.conftest import OutboundConnectionBlocked, OutboundGuard

# TEST-NET-1 (RFC 5737): documentation-only, never routed.
NON_LOOPBACK = ("192.0.2.1", 80)


def test_every_unit_test_gets_the_guard_without_asking(request: pytest.FixtureRequest) -> None:
    assert "no_outbound" in request.fixturenames
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(OutboundConnectionBlocked),
    ):
        sock.connect(NON_LOOPBACK)
    guard: OutboundGuard = request.getfixturevalue("no_outbound")
    guard.blocked.clear()


@pytest.mark.parametrize(
    "address",
    [NON_LOOPBACK, ("example.com", 443), ("10.0.0.1", 5432), ("db", 5432)],
)
def test_non_loopback_connect_is_blocked_and_recorded(
    no_outbound: OutboundGuard, address: tuple[str, int]
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(OutboundConnectionBlocked):
            sock.connect(address)
        with pytest.raises(OutboundConnectionBlocked):
            sock.connect_ex(address)
    assert no_outbound.blocked == [address, address]
    no_outbound.blocked.clear()  # expected here; otherwise teardown fails the test


def test_ipv6_non_loopback_connect_is_blocked(no_outbound: OutboundGuard) -> None:
    address = ("2001:db8::1", 80, 0, 0)  # documentation prefix (RFC 3849)
    with (
        socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock,
        pytest.raises(OutboundConnectionBlocked),
    ):
        sock.connect(address)
    no_outbound.blocked.clear()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_loopback_connect_is_allowed(no_outbound: OutboundGuard, host: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.connect((host, port))
    assert no_outbound.blocked == []


def test_swallowed_attempt_still_fails_the_test(no_outbound: OutboundGuard) -> None:
    """Code that catches every exception cannot hide an outbound attempt."""
    # contextlib.suppress stands in for code that catches and hides every error.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock, suppress(Exception):
        sock.connect(NON_LOOPBACK)
    with pytest.raises(pytest.fail.Exception, match=r"192\.0\.2\.1"):
        no_outbound.assert_no_blocked_attempts()
    no_outbound.blocked.clear()


async def test_asyncio_connections_are_guarded(no_outbound: OutboundGuard) -> None:
    with pytest.raises(OutboundConnectionBlocked):
        await asyncio.open_connection(*NON_LOOPBACK)
    assert no_outbound.blocked == [NON_LOOPBACK]
    no_outbound.blocked.clear()
