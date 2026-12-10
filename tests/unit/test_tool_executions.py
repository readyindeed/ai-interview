"""Tool execution metadata without a database (M05 D11; REA-85).

* ``result_counts``: the per-tool counts of ``result_meta``, read from the
  result text the model saw; never a value.
* ``ToolResultMeta``: the validated ``result_meta`` shape (``schema_version`` 1).
* The executor's ``on_handled`` callback: once per requested call, in order,
  rejected calls included, right after the call is handled.
* ``ToolJournal``: sequence, record and debug trace of each call; a failing
  write never reaches the turn.
* ``record_tool_execution``: one ``tool_executed`` log line with ids, name,
  status and timings only; a failure is logged, never raised.
"""

import asyncio
import json
import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from app.interview.domain.phases import Phase
from app.interview.tool_journal import ToolJournal
from app.interview.tools.budget import ToolBudget
from app.interview.tools.contracts import ToolErrorCode, ToolName
from app.interview.tools.executor import (
    ExecutedCall,
    RequestedCall,
    ToolCallOutcome,
    execute_tool_calls,
)
from app.interview.tools.result_meta import result_counts
from app.observability.tool_executions import (
    ToolExecutionRecord,
    ToolResultMeta,
    record_tool_execution,
)
from tests.unit.test_interview_tools_executor import (
    CAPACITY_ARGS,
    INPUTS,
    NOTHING,
    Spy,
    call,
    capacity_args,
)

SENTINEL = "SENTINEL-arg-5f1d"
LLM_CALL = uuid.UUID(int=41)


def _canvas_args(*analyses: str, **ids: str | None) -> str:
    return json.dumps(
        {
            "analyses": list(analyses),
            "from_node_id": ids.get("from_node_id"),
            "to_node_id": ids.get("to_node_id"),
            "node_id": ids.get("node_id"),
            "max_paths": None,
        }
    )


# --- result_counts ----------------------------------------------------------------------


async def _text(name: str, arguments: str, phase: Phase) -> tuple[ToolName, str]:
    executed = await execute_tool_calls(
        [RequestedCall(id="c", name=name, arguments_raw=arguments)],
        phase=phase,
        budget=ToolBudget(),
        inputs=INPUTS,
        staged=NOTHING,
        tools=Spy().tools(),
    )
    [handled] = executed.calls
    assert handled.outcome.status == "succeeded"
    return ToolName(name), handled.text


async def test_capacity_counts_computed_fields_and_missing_inputs() -> None:
    name, text = await _text("estimate_capacity", CAPACITY_ARGS, Phase.CAPACITY_ESTIMATION)
    # Users, reads and writes are given; both byte sizes and retention are not.
    assert result_counts(name, text) == {"fields_computed": 4, "missing_inputs": 3}


async def test_canvas_counts_what_the_result_returned_never_a_label() -> None:
    arguments = _canvas_args(
        "summary", "cycles", "disconnected_nodes", "dependencies", node_id="n1"
    )
    name, text = await _text("inspect_canvas", arguments, Phase.HIGH_LEVEL_DESIGN)
    counts = result_counts(name, text)
    assert counts == {
        "node_count": 1,
        "edge_count": 0,
        "cycles_returned": 0,
        "disconnected_nodes_returned": 1,
        "components_returned": 1,
        "dependencies_returned": 0,
        "labels_returned": 1,
    }
    assert all(isinstance(value, int) for value in counts.values())


async def test_constraint_counts_the_staged_constraint() -> None:
    arguments = json.dumps({"constraint_id": "regional-outage"})
    name, text = await _text("add_constraint", arguments, Phase.DEEP_DIVE)
    assert result_counts(name, text) == {"constraints_staged": 1}


def test_canvas_counts_follow_the_trimmed_text() -> None:
    text = (
        '{"ok":true,"data_trust":"untrusted_candidate_content","truncated":true,'
        '"result":{"paths":[["n1","n2"]],"dependencies":{"upstream":["n2"],"downstream":[]},'
        '"labels":{"n1":"a","n2":"b"}}}'
    )
    assert result_counts(ToolName.INSPECT_CANVAS, text) == {
        "paths_returned": 1,
        "dependencies_returned": 1,
        "labels_returned": 2,
    }


def test_a_failure_or_unreadable_text_has_no_counts() -> None:
    failure = '{"ok":false,"error":{"code":"tool_failed","message":"x"}}'
    assert result_counts(ToolName.ESTIMATE_CAPACITY, failure) == {}
    assert result_counts(ToolName.INSPECT_CANVAS, "not json") == {}


# --- ToolResultMeta ---------------------------------------------------------------------


def test_result_meta_holds_counts_and_sizes_only() -> None:
    meta = ToolResultMeta(result_bytes=120, truncated=True, paths_returned=2)
    assert meta.model_dump(mode="json", exclude_none=True) == {
        "schema_version": 1,
        "result_bytes": 120,
        "truncated": True,
        "paths_returned": 2,
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"label": SENTINEL},
        {"arguments": SENTINEL},
        {"paths_returned": SENTINEL},
        {"result_bytes": -1},
    ],
)
def test_result_meta_refuses_anything_but_known_counts(extra: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ToolResultMeta.model_validate({"result_bytes": 1, "truncated": False, **extra})


async def test_every_tools_counts_are_valid_result_meta() -> None:
    for name, arguments, phase in (
        ("estimate_capacity", CAPACITY_ARGS, Phase.CAPACITY_ESTIMATION),
        (
            "inspect_canvas",
            _canvas_args("summary", "cycles", "disconnected_nodes", "dependencies", node_id="n1"),
            Phase.DEEP_DIVE,
        ),
        ("add_constraint", json.dumps({"constraint_id": "regional-outage"}), Phase.DEEP_DIVE),
    ):
        tool, text = await _text(name, arguments, phase)
        ToolResultMeta(result_bytes=1, truncated=False, **result_counts(tool, text))


# --- executor: on_handled ---------------------------------------------------------------


async def test_on_handled_sees_every_call_in_order_with_its_counts() -> None:
    seen: list[ExecutedCall] = []

    async def on_handled(handled: ExecutedCall) -> None:
        seen.append(handled)

    calls = [
        call(1),
        call(2, name="no_such_tool"),
        call(3),  # a duplicate of call 1
        call(4, arguments='{"daily_active_users": "x"'),
        call(5, arguments=capacity_args(2000)),
    ]
    executed = await execute_tool_calls(
        calls,
        phase=Phase.CAPACITY_ESTIMATION,
        budget=ToolBudget(),
        inputs=INPUTS,
        staged=NOTHING,
        tools=Spy().tools(),
        on_handled=on_handled,
    )
    assert seen == list(executed.calls)
    assert [h.outcome.status for h in seen] == [
        "succeeded",
        ToolErrorCode.UNKNOWN_TOOL,
        ToolErrorCode.DUPLICATE_TOOL_CALL,
        ToolErrorCode.INVALID_ARGUMENTS,
        "succeeded",
    ]
    assert seen[0].outcome.counts == {"fields_computed": 4, "missing_inputs": 3}
    assert all(h.outcome.counts == {} for h in seen[1:4])


async def test_a_handled_call_is_reported_before_the_next_one_runs() -> None:
    order: list[str] = []
    spy = Spy()

    async def on_handled(handled: ExecutedCall) -> None:
        order.append(f"handled {handled.call.id}")

    tools = spy.tools()

    def tracking(name: ToolName) -> Any:
        async def run(*args: Any) -> Any:
            order.append(f"run {name}")
            return await tools[name](*args)

        return run

    await execute_tool_calls(
        [call(1), call(2, arguments=capacity_args(5))],
        phase=Phase.CAPACITY_ESTIMATION,
        budget=ToolBudget(),
        inputs=INPUTS,
        staged=NOTHING,
        tools={name: tracking(name) for name in ToolName},
        on_handled=on_handled,
    )
    assert order == [
        "run estimate_capacity",
        "handled call_1",
        "run estimate_capacity",
        "handled call_2",
    ]


# --- ToolJournal ------------------------------------------------------------------------


class FakeTrace:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, Any], uuid.UUID | None]] = []

    async def write(
        self, kind: str, payload: Mapping[str, Any], *, llm_call_id: uuid.UUID | None = None
    ) -> None:
        self.rows.append((kind, dict(payload), llm_call_id))


class Recorder:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.records: list[ToolExecutionRecord] = []
        self.error = error

    async def __call__(self, record: ToolExecutionRecord) -> None:
        if self.error is not None:
            raise self.error
        self.records.append(record)


def _journal(recorder: Recorder, trace: FakeTrace | None = None) -> ToolJournal:
    return ToolJournal(
        recorder,
        session_id=uuid.UUID(int=1),
        turn_id=uuid.UUID(int=2),
        attempt=3,
        trace=trace,  # type: ignore[arg-type]
    )


def _outcome(call_id: str, **overrides: Any) -> ToolCallOutcome:
    values: dict[str, Any] = {
        "call_id": call_id,
        "tool_name": "estimate_capacity",
        "status": "succeeded",
        "executed": True,
        "duration_ms": 1.6,
        "result_bytes": 90,
        "truncated": False,
        "counts": {"fields_computed": 2, "missing_inputs": 0},
    }
    values.update(overrides)
    return ToolCallOutcome(**values)


async def test_the_journal_numbers_calls_across_steps_and_builds_each_record() -> None:
    recorder = Recorder()
    journal = _journal(recorder)
    first = RequestedCall(id="call_1", name="estimate_capacity", arguments_raw=SENTINEL)
    second = RequestedCall(id="call_2", name="x" * 80, arguments_raw=SENTINEL)
    await journal.handled(
        first,
        _outcome("call_1"),
        '{"ok":true}',
        llm_call_id=LLM_CALL,
        iteration=1,
        phase=Phase.CAPACITY_ESTIMATION,
    )
    await journal.handled(
        second,
        _outcome(
            "call_2",
            tool_name="x" * 64,
            status=ToolErrorCode.UNKNOWN_TOOL,
            executed=False,
            duration_ms=None,
            result_bytes=70,
            counts={},
        ),
        None,
        llm_call_id=LLM_CALL,
        iteration=4,
        phase=Phase.CAPACITY_ESTIMATION,
    )
    one, two = recorder.records
    assert (one.sequence, two.sequence) == (1, 2)
    assert one == ToolExecutionRecord(
        session_id=uuid.UUID(int=1),
        turn_id=uuid.UUID(int=2),
        turn_attempt=3,
        llm_call_id=LLM_CALL,
        iteration=1,
        sequence=1,
        tool_name="estimate_capacity",
        provider_tool_call_id="call_1",
        phase="capacity_estimation",
        status="succeeded",
        duration_ms=2,
        result_meta=ToolResultMeta(
            result_bytes=90, truncated=False, fields_computed=2, missing_inputs=0
        ),
    )
    assert (two.tool_name, two.status, two.duration_ms, two.iteration) == (
        "x" * 64,
        "unknown_tool",
        None,
        4,
    )
    assert SENTINEL not in repr(recorder.records)


async def test_the_journal_traces_arguments_and_result_only_with_a_writer() -> None:
    trace = FakeTrace()
    journal = _journal(Recorder(), trace)
    requested = RequestedCall(id="call_1", name="estimate_capacity", arguments_raw=SENTINEL)
    await journal.handled(
        requested,
        _outcome("call_1"),
        '{"ok":true,"result":{}}',
        llm_call_id=LLM_CALL,
        iteration=2,
        phase=Phase.DEEP_DIVE,
    )
    [(kind, payload, llm_call_id)] = trace.rows
    assert (kind, llm_call_id) == ("tool_execution", LLM_CALL)
    assert payload == {
        "tool_name": "estimate_capacity",
        "provider_tool_call_id": "call_1",
        "iteration": 2,
        "sequence": 1,
        "phase": "deep_dive",
        "status": "succeeded",
        "arguments_raw": SENTINEL,
        "result": '{"ok":true,"result":{}}',
    }


async def test_a_failing_recorder_never_reaches_the_turn_and_the_trace_is_still_written() -> None:
    trace = FakeTrace()
    journal = _journal(Recorder(error=RuntimeError(SENTINEL)), trace)
    requested = RequestedCall(id="call_1", name="estimate_capacity", arguments_raw=SENTINEL)
    with capture_logs() as logs:
        await journal.handled(
            requested,
            _outcome("call_1"),
            "{}",
            llm_call_id=LLM_CALL,
            iteration=1,
            phase=Phase.DEEP_DIVE,
        )
    assert len(trace.rows) == 1
    [failed] = [line for line in logs if line["event"] == "tool_execution_record_failed"]
    assert failed["error_type"] == "RuntimeError"
    assert SENTINEL not in repr(logs)


async def test_a_cancelled_caller_does_not_stop_the_write() -> None:
    started, release = asyncio.Event(), asyncio.Event()
    written: list[ToolExecutionRecord] = []

    async def slow(record: ToolExecutionRecord) -> None:
        started.set()
        await release.wait()
        written.append(record)

    journal = ToolJournal(
        slow, session_id=uuid.UUID(int=1), turn_id=uuid.UUID(int=2), attempt=1, trace=None
    )
    requested = RequestedCall(id="call_1", name="estimate_capacity", arguments_raw="{}")
    task = asyncio.create_task(
        journal.handled(
            requested,
            _outcome("call_1"),
            "{}",
            llm_call_id=LLM_CALL,
            iteration=1,
            phase=Phase.DEEP_DIVE,
        )
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert len(written) == 1


# --- record_tool_execution --------------------------------------------------------------


def _record(**overrides: Any) -> ToolExecutionRecord:
    values: dict[str, Any] = {
        "session_id": uuid.UUID(int=1),
        "turn_id": uuid.UUID(int=2),
        "turn_attempt": 1,
        "llm_call_id": LLM_CALL,
        "iteration": 1,
        "sequence": 1,
        "tool_name": "inspect_canvas",
        "provider_tool_call_id": "call_1",
        "phase": "deep_dive",
        "status": "succeeded",
        "duration_ms": 3,
        "result_meta": ToolResultMeta(result_bytes=10, truncated=False, labels_returned=1),
    }
    values.update(overrides)
    return ToolExecutionRecord(**values)


class _Broken:
    """A sessionmaker whose session fails on enter."""

    def __call__(self) -> Any:
        return self

    async def __aenter__(self) -> Any:
        raise OSError(SENTINEL)

    async def __aexit__(self, *exc: object) -> None:
        return None


async def test_the_log_line_holds_ids_name_status_and_timings_only() -> None:
    with capture_logs() as logs, pytest.raises(OSError):
        await record_tool_execution(_Broken(), _record())  # type: ignore[arg-type]
    [line] = [entry for entry in logs if entry["event"] == "tool_executed"]
    assert line == {
        "event": "tool_executed",
        "log_level": "info",
        "session_id": str(uuid.UUID(int=1)),
        "turn_id": str(uuid.UUID(int=2)),
        "turn_attempt": 1,
        "llm_call_id": str(LLM_CALL),
        "tool_name": "inspect_canvas",
        "status": "succeeded",
        "duration_ms": 3,
        "iteration": 1,
        "sequence": 1,
        "recorded": False,
    }
    assert SENTINEL not in repr(logs)
