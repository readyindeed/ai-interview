"""The ``no_outbound`` guard itself (D13).

It is a regression check, not a sandbox: it only sees connections made through
``socket.socket.connect`` / ``connect_ex``.
"""

import asyncio
import asyncio.proactor_events
import asyncio.selector_events
import ipaddress
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from tests.outbound_guard import OutboundConnectionBlocked, OutboundGuard, resolve_destinations

REPO_ROOT = Path(__file__).resolve().parents[2]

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


# --- Hardening (REA-11) -----------------------------------------------------------


def _event_loops() -> list[Any]:
    loops: list[Any] = [pytest.param(asyncio.SelectorEventLoop, id="selector")]
    if sys.platform == "win32":
        loops.append(pytest.param(asyncio.ProactorEventLoop, id="proactor"))
    return loops


@pytest.mark.parametrize("loop_factory", _event_loops())
def test_event_loop_sock_connect_is_guarded(
    no_outbound: OutboundGuard, loop_factory: Callable[[], asyncio.AbstractEventLoop]
) -> None:
    """The Windows proactor loop never calls socket.connect, so sock_connect is patched too."""

    async def attempt() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setblocking(False)
            await asyncio.get_running_loop().sock_connect(sock, NON_LOOPBACK)

    loop = loop_factory()
    try:
        started = time.monotonic()
        with pytest.raises(OutboundConnectionBlocked):
            loop.run_until_complete(attempt())
        assert time.monotonic() - started < 1  # blocked before any real attempt
    finally:
        loop.close()
    assert no_outbound.blocked == [NON_LOOPBACK]  # recorded once, not once per layer
    no_outbound.blocked.clear()


@pytest.mark.parametrize("loop_factory", _event_loops())
def test_event_loop_loopback_connect_is_allowed(
    no_outbound: OutboundGuard, loop_factory: Callable[[], asyncio.AbstractEventLoop]
) -> None:
    async def attempt(port: int) -> None:
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        await writer.wait_closed()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        loop = loop_factory()
        try:
            loop.run_until_complete(attempt(server.getsockname()[1]))
        finally:
            loop.close()
    assert no_outbound.blocked == []


def test_guard_is_removed_after_the_test() -> None:
    guard = OutboundGuard()
    originals = (
        socket.socket.connect,
        asyncio.selector_events.BaseSelectorEventLoop.sock_connect,
        asyncio.proactor_events.BaseProactorEventLoop.sock_connect,
    )
    guard.install()
    assert socket.socket.connect is not originals[0]
    guard.uninstall()
    # The fixture's own patch is still active underneath; uninstall restores exactly that.
    assert (
        socket.socket.connect,
        asyncio.selector_events.BaseSelectorEventLoop.sock_connect,
        asyncio.proactor_events.BaseProactorEventLoop.sock_connect,
    ) == originals


def test_allowlist_admits_only_the_listed_address_and_port() -> None:
    guard = OutboundGuard(allowed=resolve_destinations([("192.0.2.10", 5432)]))
    assert guard.is_allowed(socket.AF_INET, ("192.0.2.10", 5432))
    assert not guard.is_allowed(socket.AF_INET, ("192.0.2.10", 5433))
    assert not guard.is_allowed(socket.AF_INET, ("192.0.2.11", 5432))
    assert guard.is_allowed(socket.AF_INET, ("127.0.0.1", 9))  # loopback stays allowed


def test_allowlisted_host_names_also_allow_their_resolved_addresses() -> None:
    allowed = resolve_destinations([("localhost", 5432)])
    assert ("localhost", 5432) in allowed
    assert any(ipaddress.ip_address(host).is_loopback for host, _ in allowed if host != "localhost")


@pytest.mark.parametrize("swallow", [False, True], ids=["raised", "swallowed"])
def test_meta_a_test_that_tries_example_com_fails(tmp_path: Path, swallow: bool) -> None:
    """Runs a separate pytest session with the real fixture and expects it to fail."""
    (tmp_path / "conftest.py").write_text(
        "from tests.conftest import no_outbound, outbound_allowlist  # noqa: F401\n"
    )
    attempt = 'sock.connect(("example.com", 80))'
    if swallow:
        attempt = f"try:\n            {attempt}\n        except Exception:\n            pass"
    (tmp_path / "test_reaches_out.py").write_text(
        "import socket\n\n\n"
        "def test_reaches_out(no_outbound):\n"
        "    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:\n"
        f"        {attempt}\n"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    environment = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    result = subprocess.run(  # noqa: S603  # fixed arguments, test only
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", str(tmp_path)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "'example.com', 80" in output
    assert ("1 error" if swallow else "1 failed") in output
