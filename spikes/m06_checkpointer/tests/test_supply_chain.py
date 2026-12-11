"""The lock result (M06 A16) and the license note (M06 D13)."""

import sysconfig
import tomllib
from importlib.metadata import metadata
from pathlib import Path

SPIKE_DIR = Path(__file__).resolve().parents[1]
ROOT = SPIKE_DIR.parents[1]
NEW = {
    "langgraph-checkpoint-postgres": "3.2.1",
    "psycopg": "3.3.9",
    "psycopg-binary": "3.3.9",
    "psycopg-pool": "3.3.3",
}


def load(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def locked(directory: Path) -> dict[str, dict]:
    return {p["name"]: p for p in load(directory / "uv.lock")["package"]}


def test_the_candidates_resolve_under_the_apps_cutoffs() -> None:
    spike, app = (load(d / "pyproject.toml")["tool"]["uv"] for d in (SPIKE_DIR, ROOT))
    for key in ("exclude-newer", "exclude-newer-package"):
        assert spike[key] == app[key]
    packages = locked(SPIKE_DIR)
    assert {name: packages[name]["version"] for name in NEW} == NEW
    for name in NEW:
        assert all(wheel["hash"].startswith("sha256:") for wheel in packages[name]["wheels"])


def test_no_package_the_app_locks_changes_version() -> None:
    spike, app = locked(SPIKE_DIR), locked(ROOT)
    shared = spike.keys() & app.keys()
    changed = {
        name: (app[name]["version"], spike[name]["version"])
        for name in shared
        if app[name]["version"] != spike[name]["version"]
    }
    print(f"EVIDENCE lock: {len(shared)} shared, new={sorted(spike.keys() - app.keys())}")
    assert changed == {}
    assert spike["langgraph-checkpoint"]["version"] == "4.3.2"
    assert spike["ormsgpack"]["version"] == "1.13.1"
    assert spike["orjson"]["version"] == "3.13.0"


def test_python_314_wheels_exist() -> None:
    names = [w["url"].rsplit("/", 1)[-1] for w in locked(SPIKE_DIR)["psycopg-binary"]["wheels"]]
    for platform in ("win_amd64", "manylinux2014_x86_64", "macosx_11_0_arm64"):
        assert any("-cp314-cp314-" in name and platform in name for name in names), platform


def test_no_unexpected_startup_hooks() -> None:
    site = Path(sysconfig.get_path("purelib"))
    hooks = {p.name for p in site.glob("*.pth")} | {p.name for p in site.glob("*customize.py")}
    assert hooks <= {"_editable_impl_ai_interview.pth"}


def test_licenses() -> None:
    found = {n: metadata(n).get("License-Expression") or metadata(n).get("License") for n in NEW}
    print(f"EVIDENCE licenses: {found}")
    assert found == {
        "langgraph-checkpoint-postgres": "MIT",
        "psycopg": "LGPL-3.0-only",
        "psycopg-binary": "LGPL-3.0-only",
        "psycopg-pool": "LGPL-3.0-only",
    }
