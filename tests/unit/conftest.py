import pytest

from tests.outbound_guard import OutboundGuard


@pytest.fixture(autouse=True)
def _unit_tests_have_no_outbound(no_outbound: OutboundGuard) -> OutboundGuard:
    """D13: every unit test runs with the ``no_outbound`` guard active."""
    return no_outbound
