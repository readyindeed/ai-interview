"""Session setup: the app's offline environment, then the outbound guard.

Both happen at conftest import, before pytest imports a test module, so even a
module-level import of the app's LiteLLM adapter runs offline and guarded.
Every test fails if anything tried to leave loopback (keyless part: no network).
"""

from collections.abc import Iterator

from app.llm.offline import ensure_offline_env

ensure_offline_env()

import pytest  # noqa: E402

from spike.guard import OutboundGuard  # noqa: E402

_SESSION_GUARD = OutboundGuard()
_SESSION_GUARD.install()


def _fail_if_attempted(when: str) -> None:
    attempts = list(_SESSION_GUARD.attempts)
    if attempts:
        _SESSION_GUARD.attempts.clear()
        pytest.fail(f"outbound attempt {when}: {attempts}", pytrace=False)


@pytest.fixture(autouse=True)
def _no_outbound() -> Iterator[None]:
    _fail_if_attempted("before this test (during collection or an earlier test)")
    yield
    _fail_if_attempted("during this test")
