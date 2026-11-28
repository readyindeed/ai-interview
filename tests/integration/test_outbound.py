"""The outbound guard in integration tests: the test database, and nothing else (D13)."""

import socket

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.outbound_guard import OutboundConnectionBlocked, OutboundGuard


def test_the_guard_is_active_and_allows_the_test_database(
    request: pytest.FixtureRequest, test_database_url: str, no_outbound: OutboundGuard
) -> None:
    assert "no_outbound" in request.fixturenames
    url = make_url(test_database_url)
    assert (url.host, url.port) in no_outbound.allowed


async def test_the_test_database_is_reachable(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        assert (await connection.execute(text("SELECT 1"))).scalar_one() == 1


def test_other_destinations_are_still_blocked(no_outbound: OutboundGuard) -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(OutboundConnectionBlocked),
    ):
        sock.connect(("192.0.2.1", 5432))  # TEST-NET-1, the database port on another host
    no_outbound.blocked.clear()
