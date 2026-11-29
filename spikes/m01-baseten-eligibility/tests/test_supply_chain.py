"""The synced environment matches the lock, with no startup hooks."""

import re
import site
import sysconfig
import tomllib
from importlib.metadata import version
from pathlib import Path

SPIKE_ROOT = Path(__file__).resolve().parents[1]
LOCK = tomllib.loads((SPIKE_ROOT / "uv.lock").read_text(encoding="utf-8"))
KNOWN_PTH = re.compile(r"^(distutils-precedence|_virtualenv|__editable__\..+)\.pth$")


def _locked(name: str) -> dict[str, object]:
    [entry] = [p for p in LOCK["package"] if p["name"] == name]
    return entry


def test_litellm_is_exactly_the_m00_reviewed_release() -> None:
    entry = _locked("litellm")
    assert entry["version"] == "1.111.0"
    assert version("litellm") == "1.111.0"
    sdist = entry["sdist"]
    assert isinstance(sdist, dict)
    # The hash recorded in docs/development/experiments/M00-llm-dependency-spike.md.
    assert sdist["hash"] == (
        "sha256:8299dd2b83ff5994269c3dbd6be73b63df58b20857154a6e08e9e7d82f2a9fad"
    )


def test_exemption_admits_nothing_younger_than_the_cutoff() -> None:
    config = tomllib.loads((SPIKE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    uv = config["tool"]["uv"]
    assert uv["exclude-newer"] == "2026-11-21T00:00:00Z"
    assert uv["exclude-newer-package"] == {"litellm": "2026-11-25T02:00:00Z"}


def test_every_locked_package_has_hashes() -> None:
    for package in LOCK["package"]:
        if package.get("source", {}).get("registry") is None:
            continue
        artifacts = [package.get("sdist"), *package.get("wheels", [])]
        assert any(a and str(a.get("hash", "")).startswith("sha256:") for a in artifacts), package[
            "name"
        ]


def test_no_unexpected_startup_hooks() -> None:
    dirs = {Path(p) for p in site.getsitepackages()} | {Path(sysconfig.get_paths()["purelib"])}
    unexpected = [
        f.name
        for d in dirs
        if d.is_dir()
        for f in d.iterdir()
        if (f.suffix == ".pth" and not KNOWN_PTH.match(f.name))
        or f.stem in {"sitecustomize", "usercustomize"}
    ]
    assert unexpected == [], unexpected
