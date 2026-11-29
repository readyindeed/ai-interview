import pytest

from tests.outbound_guard import OutboundGuard


@pytest.fixture(autouse=True)
def _unit_tests_have_no_outbound(no_outbound: OutboundGuard) -> OutboundGuard:
    """D13: every unit test runs with the ``no_outbound`` guard active."""
    return no_outbound


@pytest.fixture(autouse=True)
def _no_startup_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests have no database: the lifespan's turn sweep (REA-59) is a no-op.

    ``tests/unit/test_startup_sweep.py`` replaces it again to test the wiring;
    ``tests/integration`` runs the real one.
    """
    import app.factory

    async def no_sweep(sessionmaker: object) -> int:
        return 0

    monkeypatch.setattr(app.factory, "sweep_running_turns", no_sweep)
