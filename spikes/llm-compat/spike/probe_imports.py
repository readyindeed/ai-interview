"""Import the LLM stack under the outbound guard and report what was attempted.

Run in a fresh interpreter (``python -m spike.probe_imports``), so the import
really is the first one. It prints one JSON object on stdout. The caller
decides the environment: with or without the D10 offline variables.
"""

import json
import sys

from spike.guard import OutboundGuard

MODULES = ("litellm", "langchain_litellm", "langgraph", "langgraph.checkpoint.postgres.aio")


def main() -> int:
    guard = OutboundGuard()
    guard.install()  # before any third-party import
    imported: list[str] = []
    error: str | None = None
    try:
        for name in MODULES:
            __import__(name)
            imported.append(name)
    except Exception as exc:  # report, do not hide: the caller asserts on it
        error = f"{type(exc).__name__}: {exc}"
    finally:
        guard.uninstall()
    print(json.dumps({"imported": imported, "attempts": guard.attempts, "error": error}))
    return 0 if error is None else 1


if __name__ == "__main__":
    sys.exit(main())
