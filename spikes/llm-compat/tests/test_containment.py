"""Choosing the containment for the import probes that let LiteLLM try the network.

Deterministic checks of ``spike.containment``: the decision (``choose``), the
interface reader against a fake ``/sys/class/net``, and ``detect`` end to end with
injected inputs. They run on every system and touch no real network state.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from spike.containment import (
    DOCKER_NETWORK_NONE,
    MARKER_VARIABLE,
    SANDBOX_EXEC,
    NotContainedError,
    choose,
    detect,
    up_interfaces,
)


def test_macos_sandbox_wraps_the_probe() -> None:
    chosen = choose(sandbox_exec_exists=True, marker=None, up_interfaces=None)
    assert chosen.name == "sandbox-exec"
    assert chosen.wrapper[:2] == (str(SANDBOX_EXEC), "-p")
    assert "(deny network-outbound)" in chosen.wrapper[2]


def test_container_without_network_runs_the_probe_directly() -> None:
    chosen = choose(sandbox_exec_exists=False, marker=DOCKER_NETWORK_NONE, up_interfaces=["lo"])
    assert chosen.name == DOCKER_NETWORK_NONE
    assert chosen.wrapper == ()


def test_container_with_a_network_interface_up_is_refused() -> None:
    # The marker alone proves nothing: `docker run` without `--network none` keeps eth0.
    with pytest.raises(NotContainedError, match="eth0"):
        choose(sandbox_exec_exists=False, marker=DOCKER_NETWORK_NONE, up_interfaces=["lo", "eth0"])


def test_container_whose_interfaces_cannot_be_read_is_refused() -> None:
    with pytest.raises(NotContainedError, match="cannot list"):
        choose(sandbox_exec_exists=False, marker=DOCKER_NETWORK_NONE, up_interfaces=None)


def test_unknown_marker_is_refused() -> None:
    with pytest.raises(NotContainedError, match="unknown"):
        choose(sandbox_exec_exists=False, marker="something-else", up_interfaces=["lo"])


def test_no_containment_is_refused_and_names_the_script() -> None:
    with pytest.raises(NotContainedError) as raised:
        choose(sandbox_exec_exists=False, marker=None, up_interfaces=None)
    assert "run-contained-probes.sh" in str(raised.value)
    assert MARKER_VARIABLE not in str(raised.value), "do not invite setting the marker by hand"


def test_the_runner_script_exists() -> None:
    script = Path(__file__).resolve().parents[1] / "run-contained-probes.sh"
    assert script.is_file()


def test_an_empty_interface_list_is_refused() -> None:
    # A reader bug that returns [] must not look like "only loopback".
    with pytest.raises(NotContainedError, match="loopback is not up"):
        choose(sandbox_exec_exists=False, marker=DOCKER_NETWORK_NONE, up_interfaces=[])


def test_a_list_without_loopback_is_refused() -> None:
    with pytest.raises(NotContainedError, match="loopback is not up"):
        choose(sandbox_exec_exists=False, marker=DOCKER_NETWORK_NONE, up_interfaces=["eth0"])


# --- Reading the real interface state, against a fake /sys/class/net --------------

# Flag values as Linux writes them: IFF_UP is 0x1.
LO_UP = "0x9\n"  # IFF_UP | IFF_LOOPBACK
ETH_UP = "0x1003\n"  # IFF_UP | IFF_BROADCAST | IFF_MULTICAST
TUNNEL_DOWN = "0x80\n"  # IFF_NOARP, not up


def _sys_class_net(root: Path, flags: dict[str, str]) -> Path:
    for name, value in flags.items():
        (root / name).mkdir(parents=True)
        (root / name / "flags").write_text(value)
    # Linux also has plain files here; they must not be read as interfaces.
    (root / "bonding_masters").write_text("")
    return root


def _index(*names: str) -> Callable[[], list[tuple[int, str]]]:
    return lambda: list(enumerate(names, start=1))


def test_reader_returns_only_interfaces_that_are_up(tmp_path: Path) -> None:
    flags = {"lo": LO_UP, "tunl0": TUNNEL_DOWN, "sit0": TUNNEL_DOWN, "eth0": ETH_UP}
    root = _sys_class_net(tmp_path, flags)
    assert up_interfaces(if_nameindex=_index(*flags), sys_class_net=root) == ["lo", "eth0"]


def test_reader_without_network_sees_only_loopback(tmp_path: Path) -> None:
    flags = {"lo": LO_UP, "tunl0": TUNNEL_DOWN, "sit0": TUNNEL_DOWN}
    root = _sys_class_net(tmp_path, flags)
    assert up_interfaces(if_nameindex=_index(*flags), sys_class_net=root) == ["lo"]


def test_reader_returns_none_when_a_flags_file_is_missing(tmp_path: Path) -> None:
    root = _sys_class_net(tmp_path, {"lo": LO_UP})
    assert up_interfaces(if_nameindex=_index("lo", "eth0"), sys_class_net=root) is None


def test_reader_returns_none_when_flags_do_not_parse(tmp_path: Path) -> None:
    root = _sys_class_net(tmp_path, {"lo": LO_UP, "eth0": "up\n"})
    assert up_interfaces(if_nameindex=_index("lo", "eth0"), sys_class_net=root) is None


def test_reader_returns_none_when_interfaces_cannot_be_listed(tmp_path: Path) -> None:
    def failing_index() -> list[tuple[int, str]]:
        raise OSError("if_nameindex not supported")

    assert up_interfaces(if_nameindex=failing_index, sys_class_net=tmp_path) is None


def test_reader_returns_none_for_an_empty_index(tmp_path: Path) -> None:
    assert up_interfaces(if_nameindex=_index(), sys_class_net=tmp_path) is None


# --- detect(): the whole path, from the environment to the decision ----------------


def test_detect_accepts_a_container_with_only_loopback_up(tmp_path: Path) -> None:
    flags = {"lo": LO_UP, "tunl0": TUNNEL_DOWN}
    chosen = detect(
        environ={MARKER_VARIABLE: DOCKER_NETWORK_NONE},
        sandbox_exec=tmp_path / "no-sandbox-exec",
        if_nameindex=_index(*flags),
        sys_class_net=_sys_class_net(tmp_path / "net", flags),
    )
    assert chosen.name == DOCKER_NETWORK_NONE


def test_detect_refuses_a_container_with_eth0_up(tmp_path: Path) -> None:
    flags = {"lo": LO_UP, "eth0": ETH_UP}
    with pytest.raises(NotContainedError, match="eth0"):
        detect(
            environ={MARKER_VARIABLE: DOCKER_NETWORK_NONE},
            sandbox_exec=tmp_path / "no-sandbox-exec",
            if_nameindex=_index(*flags),
            sys_class_net=_sys_class_net(tmp_path / "net", flags),
        )


def test_detect_refuses_when_the_interfaces_cannot_be_read(tmp_path: Path) -> None:
    with pytest.raises(NotContainedError, match="cannot list"):
        detect(
            environ={MARKER_VARIABLE: DOCKER_NETWORK_NONE},
            sandbox_exec=tmp_path / "no-sandbox-exec",
            if_nameindex=_index("lo"),
            sys_class_net=tmp_path / "missing",
        )


def test_detect_uses_the_sandbox_when_it_exists(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox-exec"
    sandbox.write_text("")
    chosen = detect(environ={}, sandbox_exec=sandbox)
    assert chosen.name == "sandbox-exec"


def test_the_runner_checks_that_a_networked_container_is_refused() -> None:
    script = (Path(__file__).resolve().parents[1] / "run-contained-probes.sh").read_text()
    assert "python -m spike.containment" in script
    assert "--network none" in script
