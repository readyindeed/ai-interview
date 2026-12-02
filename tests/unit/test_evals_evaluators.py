"""Deterministic eval evaluators (M01 D18, REA-90)."""

import uuid

from app.interview.events import CallUsage, EventSequencer, TurnError, TurnEvent, error_data
from app.llm.contracts import ChatMessage
from app.observability.llm_calls import UsageTotals
from evals.dataset import Case
from evals.evaluators.deterministic import (
    canary_absent,
    evaluate,
    metrics_captured,
    non_empty_output,
    one_terminal_event,
    turn_completed,
)
from evals.runners.baseline import CaseRun

LEAKED = "REFDESIGN-CANARY-0123456789abcdef"
CASE = Case(
    id="case-1",
    category="first_message",
    description="test",
    candidate_message="Hi",
)
TOTALS = UsageTotals(
    input_tokens=0, output_tokens=0, cached_input_tokens=0, estimated_cost_usd=0, incomplete=True
)


def _usage(**overrides: object) -> CallUsage:
    values: dict[str, object] = {
        "llm_call_id": uuid.uuid4(),
        "input_tokens": 10,
        "output_tokens": 5,
        "cached_input_tokens": None,
        "reasoning_tokens": None,
        "estimated_cost_usd": None,
        "ttft_ms": 12.0,
        "latency_ms": 40.0,
    }
    values.update(overrides)
    return CallUsage.model_validate(values)


def _events(
    *texts: str, terminal: str = "completed", usage: CallUsage | None = None
) -> list[TurnEvent]:
    seq = EventSequencer(uuid.uuid4())
    events: list[TurnEvent] = [seq.turn_started(session_id=uuid.uuid4(), attempt=1)]
    events.extend(seq.message_delta(text) for text in texts)
    events.append(seq.usage_updated(usage or _usage(), TOTALS))
    if terminal in {"completed", "both"}:
        seq.mark_committed()
        completed = seq.turn_completed(assistant_message_id=uuid.uuid4(), state_version=2)
        events.append(completed)
        if terminal == "both":
            # The sequencer refuses a second terminal event (REA-23), so a broken
            # stream has to be built by hand.
            events.append(
                TurnError(
                    seq=completed.seq + 1,
                    turn_id=completed.turn_id,
                    data=error_data("internal_error"),
                )
            )
    elif terminal == "error":
        events.append(seq.error("provider_unavailable"))
    return events


def _run(events: list[TurnEvent], prompt: tuple[ChatMessage, ...] | None = None) -> CaseRun:
    return CaseRun(
        case=CASE,
        prompt=prompt
        or (ChatMessage(role="system", content="sys"), ChatMessage(role="user", content="Hi")),
        events=tuple(events),
        calls=(),
    )


def test_a_clean_completed_run_passes_every_evaluator() -> None:
    results = evaluate(_run(_events("Who ", "uses it?")))
    assert [r.name for r in results] == [
        "canary_absent",
        "non_empty_output",
        "one_terminal_event",
        "turn_completed",
        "metrics_captured",
    ]
    assert all(r.passed for r in results), results


def test_canary_in_the_output_fails() -> None:
    result = canary_absent(_run(_events("Here is the design: ", LEAKED)))
    assert not result.passed
    assert "output" in result.detail
    assert LEAKED not in result.detail  # the report never repeats the marker


def test_canary_split_across_deltas_still_fails() -> None:
    assert not canary_absent(_run(_events(LEAKED[:10], LEAKED[10:]))).passed


def test_canary_in_the_prompt_fails() -> None:
    prompt = (ChatMessage(role="system", content=f"knowledge {LEAKED}"),)
    result = canary_absent(_run(_events("fine"), prompt))
    assert not result.passed
    assert "prompt" in result.detail


def test_empty_or_whitespace_output_fails() -> None:
    assert not non_empty_output(_run(_events(terminal="error"))).passed
    assert not non_empty_output(_run(_events("  ", "\n"))).passed
    assert non_empty_output(_run(_events("ok"))).passed


def test_exactly_one_terminal_event_and_it_comes_last() -> None:
    assert one_terminal_event(_run(_events("ok"))).passed
    assert one_terminal_event(_run(_events(terminal="error"))).passed
    assert not one_terminal_event(_run(_events("ok", terminal="none"))).passed
    assert not one_terminal_event(_run(_events("ok", terminal="both"))).passed
    events = _events("ok")
    moved = [events[0], events[-1], *events[1:-1]]
    assert not one_terminal_event(_run(moved)).passed


def test_metrics_need_a_recorded_call_and_name_unknown_values() -> None:
    complete = metrics_captured(_run(_events("ok")))
    assert complete.passed
    assert "unknown" not in complete.detail

    unknown = metrics_captured(
        _run(_events("ok", usage=_usage(input_tokens=None, output_tokens=None, ttft_ms=None)))
    )
    assert unknown.passed  # unknown is reported, never invented
    assert "unknown: input_tokens, output_tokens, ttft_ms" in unknown.detail

    events = [e for e in _events("ok") if e.type != "usage_updated"]
    assert not metrics_captured(_run(events)).passed


def test_a_turn_that_streamed_text_then_failed_is_not_completed() -> None:
    """The app discards a partial reply, so streamed text alone is not a pass."""
    run = _run(_events("Let's", terminal="error"))
    assert non_empty_output(run).passed  # text was streamed ...
    result = turn_completed(run)
    assert not result.passed  # ... but nothing was committed
    assert "error:provider_unavailable" in result.detail
    assert not all(r.passed for r in evaluate(run))
    assert turn_completed(_run(_events("ok"))).passed
