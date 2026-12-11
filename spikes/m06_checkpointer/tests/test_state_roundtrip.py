"""Pydantic models in the graph state and in Send payloads, after a resume.

``LANGGRAPH_STRICT_MSGPACK`` is read at import, so each mode gets its own process.
"""

import json

import pytest
from conftest import RunModule


def restored(run_module: RunModule, schema: str, strict: str) -> dict[str, object]:
    done = run_module("spike.roundtrip", schema, LANGGRAPH_STRICT_MSGPACK=strict)
    assert done.returncode == 0, done.stderr
    result: dict[str, object] = json.loads(done.stdout.splitlines()[-1])
    print(f"EVIDENCE round trip schema={schema} strict={strict}: {result}")
    return result


@pytest.mark.parametrize("strict", ["true", "false"])
def test_models_named_in_the_state_schema_come_back_equal(
    run_module: RunModule, strict: str
) -> None:
    result = restored(run_module, "typed", strict)
    assert result["strict"] == (strict == "true")
    assert result["result_type"] == "CriterionResult"
    assert result["evidence_type"] == "EvidenceRef"
    assert result["task_type"] == "CriterionTask"
    assert result["equal"] is True
    # Strict mode derives its allowlist from the annotations. Without it, LangGraph
    # still builds the models, but warns that a future version will refuse to.
    warnings = " ".join(result["warnings"])  # type: ignore[arg-type]
    assert ("will be blocked in a future version" in warnings) == (strict == "false")
    assert (warnings == "") == (strict == "true")


@pytest.mark.parametrize("strict", ["true", "false"])
def test_models_the_schema_does_not_name(run_module: RunModule, strict: str) -> None:
    result = restored(run_module, "loose", strict)
    assert result["warnings"] != []
    expected = "dict" if strict == "true" else "CriterionResult"
    assert result["result_type"] == expected


def test_the_checkpoint_path_does_not_use_orjson(run_module: RunModule) -> None:
    """orjson.dumps and loads raise in this process; run, failure and resume still work."""
    done = run_module("spike.roundtrip", "typed", SPIKE_BLOCK_ORJSON="1")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.splitlines()[-1])["orjson_blocked"] is True
    print("EVIDENCE orjson blocked: run, failure and resume completed")
