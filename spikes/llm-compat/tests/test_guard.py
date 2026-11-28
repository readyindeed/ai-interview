"""The spike's outbound guard itself.

Stricter than the app's D13 ``no_outbound``: it also sees name resolution, so a
blocked attempt is recorded with its host name (``raw.githubusercontent.com``)
instead of only an IP address, and the DNS query itself is never sent.
"""

import asyncio
import socket

import pytest

from spike.guard import OutboundBlocked, OutboundGuard

NON_LOOPBACK_IP = ("192.0.2.1", 80)  # TEST-NET-1 (RFC 5737)


@pytest.fixture
def guard() -> OutboundGuard:
    """A second, private guard on top of the session one; uninstalled after the test."""
    return OutboundGuard()


def test_session_guard_is_installed_for_every_test(session_guard: OutboundGuard) -> None:
    assert session_guard.installed


def test_blocks_and_records_non_loopback_connect(guard: OutboundGuard) -> None:
    with guard, socket.socket() as sock, pytest.raises(OutboundBlocked):
        sock.connect(NON_LOOPBACK_IP)
    assert guard.attempts == ["connect 192.0.2.1:80"]


def test_blocks_name_resolution_before_any_dns_query(guard: OutboundGuard) -> None:
    with guard:
        with pytest.raises(OutboundBlocked):
            socket.getaddrinfo("raw.githubusercontent.com", 443)
        with pytest.raises(OutboundBlocked):
            socket.gethostbyname("pypi.org")
    assert guard.attempts == ["resolve raw.githubusercontent.com", "resolve pypi.org"]


def test_blocked_attempt_looks_like_a_network_failure(guard: OutboundGuard) -> None:
    """An OSError, so libraries take their normal offline fallback path.

    Hiding is still impossible: every attempt is recorded, and the session
    guard fails the test at teardown (see conftest).
    """
    assert issubclass(OutboundBlocked, OSError)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_allows_loopback(guard: OutboundGuard, host: str) -> None:
    with guard:
        assert socket.getaddrinfo(host, 80)
    assert guard.attempts == []


def test_loopback_connect_works(guard: OutboundGuard) -> None:
    with guard, socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.socket() as client:
            client.connect(server.getsockname())
    assert guard.attempts == []


async def test_asyncio_resolution_is_guarded(guard: OutboundGuard) -> None:
    with guard, pytest.raises(OutboundBlocked):
        await asyncio.open_connection("example.com", 443)
    assert guard.attempts == ["resolve example.com"]


def test_uninstall_restores_the_previous_functions(guard: OutboundGuard) -> None:
    before = (socket.socket.connect, socket.getaddrinfo)
    with guard:
        assert socket.getaddrinfo is not before[1]
    assert (socket.socket.connect, socket.getaddrinfo) == before


def test_langsmith_pytest_plugin_is_not_loaded(request: pytest.FixtureRequest) -> None:
    """langsmith ships a ``pytest11`` plugin that pytest would import before the
    conftest sets ``LANGSMITH_TRACING=false``; pyproject disables it."""
    assert not request.config.pluginmanager.has_plugin("langsmith_plugin")
