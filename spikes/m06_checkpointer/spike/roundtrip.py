"""Fail a run, resume it with a new saver, and report the types that came back.

python -m spike.roundtrip typed|loose    (prints one JSON line)
"""

# ruff: noqa: E402 (the orjson block must come before the other imports)

import logging
import os
import sys

ORJSON_BLOCKED = bool(os.environ.get("SPIKE_BLOCK_ORJSON"))
if ORJSON_BLOCKED:
    # langgraph imports orjson (through langgraph_sdk), so the import must work.
    # Replace its functions before anyone imports them: any use now fails.
    import orjson

    def _blocked(*args: object, **kwargs: object) -> None:
        raise RuntimeError("orjson was used")

    orjson.dumps = orjson.loads = _blocked  # type: ignore[assignment]

import asyncio
import json
from typing import Any

from langgraph.checkpoint.serde import _msgpack

from spike.db import open_saver, run
from spike.graph import INITIAL, LooseState, Probe, ReportState, build_graph, result_for, run_config
from spike.scenarios import reach

CONFIG = run_config("roundtrip")


async def main(url: str, schema: type) -> dict[str, Any]:
    failing = Probe(hold=("c1", "c2", "c3", "c4", "c5", "c6"), fail="c6")
    async with open_saver(url) as (_, saver):
        await saver.setup()
        graph = build_graph(failing, saver, schema=schema)
        task = asyncio.create_task(graph.ainvoke(INITIAL, CONFIG, durability="sync"))
        await reach(failing, ["c1", "c2", "c3", "c4", "c5"])
        failing.release("c6")
        await asyncio.gather(task, return_exceptions=True)

    resumed = Probe()
    async with open_saver(url) as (_, saver):
        graph = build_graph(resumed, saver, schema=schema)
        state = await graph.ainvoke(None, CONFIG, durability="sync")
    kept = state["results"]["c1"]  # from the checkpoint, not re-run
    refs = kept["evidence_refs"] if isinstance(kept, dict) else kept.evidence_refs
    return {
        "rerun": sorted(resumed.started),
        "result_type": type(kept).__name__,
        "evidence_type": type(refs[0]).__name__,
        "task_type": resumed.task_types["c6"],
        "equal": kept == result_for("c1"),
    }


class Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage()[:160])


if __name__ == "__main__":
    collect = Collect()
    logging.getLogger().addHandler(collect)
    schema = {"typed": ReportState, "loose": LooseState}[sys.argv[1]]
    result = run(main(os.environ["APP_DATABASE_URL"], schema))
    result["strict"] = _msgpack.STRICT_MSGPACK_ENABLED
    result["warnings"] = sorted(set(collect.messages))
    result["orjson_blocked"] = ORJSON_BLOCKED
    print(json.dumps(result))
