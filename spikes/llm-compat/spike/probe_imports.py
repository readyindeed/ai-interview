"""Import the LLM stack under the outbound guard and report what was attempted.

Run in a fresh interpreter (``python -m spike.probe_imports [--wait SECONDS]``),
so the import really is the first one. It prints one JSON object on stdout.
The caller decides the environment (with or without the D10 offline variables)
and the proxy and sandbox around it.

Since 1.111.0, LiteLLM fetches its remote cost map in a background Rust thread,
which the process exit would otherwise cut off before it tries anything:

* ``--wait SECONDS`` sleeps a fixed time after the import (for the offline case,
  where nothing should happen);
* ``--wait-for-fetch SECONDS`` polls LiteLLM's own record until the fetch has a
  result (a fallback reason or a remote source), up to that deadline.
"""

import argparse
import json
import sys
import time
from typing import Any

from spike.guard import OutboundGuard

MODULES = ("litellm", "langchain_litellm", "langgraph", "langgraph.checkpoint.postgres.aio")


def _cost_map_source() -> dict[str, Any] | None:
    from litellm.litellm_core_utils.get_model_cost_map import get_model_cost_map_source_info

    info = get_model_cost_map_source_info()
    return {k: info[k] for k in ("source", "url", "is_env_forced", "fallback_reason")}


def _wait_for_fetch(deadline_seconds: float) -> None:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        source = _cost_map_source()
        if source and (source["fallback_reason"] or source["source"] == "remote"):
            return
        time.sleep(0.2)


def main() -> int:
    parser = argparse.ArgumentParser()
    wait = parser.add_mutually_exclusive_group()
    wait.add_argument("--wait", type=float, default=0.0)
    wait.add_argument("--wait-for-fetch", type=float, default=None)
    args = parser.parse_args()

    guard = OutboundGuard()
    guard.install()  # before any third-party import
    imported: list[str] = []
    error: str | None = None
    source: dict[str, Any] | None = None
    try:
        for name in MODULES:
            __import__(name)
            imported.append(name)
        if args.wait_for_fetch is not None:
            _wait_for_fetch(args.wait_for_fetch)
        else:
            time.sleep(args.wait)
        source = _cost_map_source()
    except Exception as exc:  # report, do not hide: the caller asserts on it
        error = f"{type(exc).__name__}: {exc}"
    finally:
        guard.uninstall()
    report = {"imported": imported, "attempts": guard.attempts, "error": error}
    report["cost_map_source"] = source
    print(json.dumps(report))
    return 0 if error is None else 1


if __name__ == "__main__":
    sys.exit(main())
