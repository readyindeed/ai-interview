"""Session setup: offline environment first, then the outbound guard.

Both happen at conftest import, before pytest imports any test module, so even
module-level ``import litellm`` runs offline and guarded.
"""

from collections.abc import Iterator

from spike.offline_env import apply_offline_env

apply_offline_env()

import pytest  # noqa: E402

from spike.guard import OutboundGuard  # noqa: E402

_SESSION_GUARD = OutboundGuard()
_SESSION_GUARD.install()


def _fail_if_attempted(when: str) -> None:
    if _SESSION_GUARD.attempts:
        attempts = list(_SESSION_GUARD.attempts)
        _SESSION_GUARD.attempts.clear()
        pytest.fail(f"outbound attempt {when}: {attempts}", pytrace=False)


@pytest.fixture(scope="session")
def session_guard() -> OutboundGuard:
    return _SESSION_GUARD


@pytest.fixture(autouse=True)
def _no_outbound(session_guard: OutboundGuard) -> Iterator[None]:
    _fail_if_attempted("before this test (during collection or an earlier test)")
    yield
    _fail_if_attempted("during this test")
