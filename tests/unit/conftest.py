import pytest

from tests.outbound_guard import OutboundGuard


@pytest.fixture(autouse=True)
def _unit_tests_have_no_outbound(no_outbound: OutboundGuard) -> OutboundGuard:
    """D13: every unit test runs with the ``no_outbound`` guard active."""
    return no_outbound


@pytest.fixture(autouse=True)
def _no_startup_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests have no database: the lifespan's database tasks are no-ops.

    These are the turn sweep (REA-59) and the debug-trace prune (REA-46). A real
    one would look up the sentinel host ``db`` and wait for the 2 s startup
    budget in every test that builds the app (REA-131).

    ``tests/unit/test_startup_sweep.py`` and ``test_startup_prune.py`` replace
    them again to test the wiring; ``tests/integration`` runs the real ones.
    """
    import app.factory

    async def no_sweep(sessionmaker: object) -> int:
        return 0

    async def no_prune(sessionmaker: object, *, now: object) -> int:
        return 0

    monkeypatch.setattr(app.factory, "sweep_running_turns", no_sweep)
    monkeypatch.setattr(app.factory, "prune_debug_traces", no_prune)
