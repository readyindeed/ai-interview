"""How the import probes that let LiteLLM try the network are contained.

Two probes in ``tests/test_imports.py`` remove the D10 offline variables on purpose,
so LiteLLM tries a real fetch from GitHub, partly from native code that ignores
Python's socket guard and, without the proxy, every proxy variable too. Such a probe
must only run where the operating system itself blocks outbound traffic:

* ``sandbox-exec`` on macOS, with outbound network denied except loopback;
* a Docker container started with ``--network none`` (``run-contained-probes.sh``),
  on any host. Inside it, the probe checks for itself that no interface except
  loopback is up, because the marker variable alone proves nothing.

Anything else is refused. There is no fallback to an uncontained run.

``python -m spike.containment`` runs only the check: it prints the containment
or exits with status 1 and the reason. ``run-contained-probes.sh`` uses it to
confirm, on every run, that the image is refused when started with a network.
"""

import os
import socket
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
DENY_OUTBOUND = (
    "(version 1)(allow default)(deny network-outbound)"
    '(allow network-outbound (remote ip "localhost:*"))'
)
MARKER_VARIABLE = "SPIKE_CONTAINMENT"
DOCKER_NETWORK_NONE = "docker-network-none"
SYS_CLASS_NET = Path("/sys/class/net")
_IFF_UP = 0x1
_LOOPBACK = "lo"


class NotContainedError(Exception):
    """The probe would run without an OS-level outbound block."""


@dataclass(frozen=True)
class Containment:
    name: str
    # Prefix for the probe command; empty when the whole process is already contained.
    wrapper: tuple[str, ...]


def choose(
    *, sandbox_exec_exists: bool, marker: str | None, up_interfaces: list[str] | None
) -> Containment:
    """Picks the containment, or raises ``NotContainedError`` with the reason."""
    if sandbox_exec_exists:
        return Containment("sandbox-exec", (str(SANDBOX_EXEC), "-p", DENY_OUTBOUND))
    if marker is None:
        raise NotContainedError(
            "this probe lets LiteLLM try to reach GitHub, so it only runs inside an "
            "outbound block: macOS sandbox-exec, or a container without network. On "
            "other systems run spikes/llm-compat/run-contained-probes.sh"
        )
    if marker != DOCKER_NETWORK_NONE:
        raise NotContainedError(f"unknown containment {marker!r}")
    if up_interfaces is None:
        raise NotContainedError("cannot list the network interfaces to check the container")
    if _LOOPBACK not in up_interfaces:
        # Every container has loopback up; without it the list itself is suspect.
        raise NotContainedError(
            f"loopback is not up (interfaces up: {up_interfaces}); cannot trust the check"
        )
    others = [name for name in up_interfaces if name != _LOOPBACK]
    if others:
        raise NotContainedError(
            f"the container has network interfaces up besides loopback: {', '.join(others)}; "
            "start it with --network none (run-contained-probes.sh does)"
        )
    return Containment(DOCKER_NETWORK_NONE, ())


def up_interfaces(
    *,
    if_nameindex: Callable[[], list[tuple[int, str]]] = socket.if_nameindex,
    sys_class_net: Path = SYS_CLASS_NET,
) -> list[str] | None:
    """Names of the interfaces that are up (Linux ``/sys``), or None if unreadable.

    Every listed interface must have a readable, parsable ``flags`` file. One that
    does not makes the whole answer None, so an unknown interface is never
    skipped silently. An empty list is also None: there is always loopback.
    """
    try:
        names = [name for _, name in if_nameindex()]
        if not names:
            return None
        return [
            name
            for name in names
            if int((sys_class_net / name / "flags").read_text(), 16) & _IFF_UP
        ]
    except OSError, ValueError:
        return None


def detect(
    *,
    environ: Mapping[str, str] | None = None,
    sandbox_exec: Path = SANDBOX_EXEC,
    if_nameindex: Callable[[], list[tuple[int, str]]] = socket.if_nameindex,
    sys_class_net: Path = SYS_CLASS_NET,
) -> Containment:
    """The containment of the current process. The arguments exist for tests."""
    marker = (os.environ if environ is None else environ).get(MARKER_VARIABLE)
    interfaces = (
        up_interfaces(if_nameindex=if_nameindex, sys_class_net=sys_class_net)
        if marker is not None
        else None
    )
    return choose(
        sandbox_exec_exists=sandbox_exec.exists(),
        marker=marker,
        up_interfaces=interfaces,
    )


def main() -> int:
    try:
        print(detect().name)
    except NotContainedError as error:
        print(f"not contained: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
