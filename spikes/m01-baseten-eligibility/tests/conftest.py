"""Session setup: offline environment, recording proxy, then the outbound guard.

Same order as spikes/llm-compat: everything happens at conftest import, before
pytest imports a test module, so even module-level ``import litellm`` runs
offline and guarded. Every test fails if anything tried to leave loopback.
"""

import os
from collections.abc import Iterator

from spike.offline_env import apply_offline_env
from spike.recorder import RecordingProxy

apply_offline_env()
_SESSION_PROXY = RecordingProxy().__enter__()  # lives for the whole process
os.environ.update(_SESSION_PROXY.proxy_env())

import pytest  # noqa: E402

from spike.guard import OutboundGuard  # noqa: E402

_SESSION_GUARD = OutboundGuard()
_SESSION_GUARD.install()


def _fail_if_attempted(when: str) -> None:
    attempts = list(_SESSION_GUARD.attempts)
    proxied = _SESSION_PROXY.hits
    if attempts or proxied:
        _SESSION_GUARD.attempts.clear()
        _SESSION_PROXY.clear()
        pytest.fail(f"outbound attempt {when}: sockets={attempts} proxy={proxied}", pytrace=False)


@pytest.fixture(scope="session")
def session_guard() -> OutboundGuard:
    return _SESSION_GUARD


@pytest.fixture(autouse=True)
def _no_outbound(session_guard: OutboundGuard) -> Iterator[None]:
    _fail_if_attempted("before this test (during collection or an earlier test)")
    yield
    _fail_if_attempted("during this test")
