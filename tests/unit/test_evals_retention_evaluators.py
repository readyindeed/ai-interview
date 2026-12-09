"""The deterministic retention checks and one arm's metrics (M03 D15; REA-57).

Runs are built in memory: no database and no provider. Each check is ``pass``,
``fail`` or ``n/a``; n/a never enters a rate.
"""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.interview.domain.decision import InterviewDecision
from app.llm.contracts import ChatMessage
from evals.dataset import ContextRetentionCase, load_cases
from evals.evaluators.retention import (
    CHECKS,
    FIRST_REPLY_NOT_MEASURED,
    arm_summary,
    evaluate_retention,
    history_text,
)
from evals.experiment import DECISION_FIRST_PROMPT, REPO_ROOT, Arm
from evals.runners.baseline import CallRecord
from evals.runners.retention import FAKE_DECISION, RetentionRun, SummaryRecord

DEV = REPO_ROOT / "evals/datasets/workflow/context_retention/dev/cases.jsonl"
SUMMARIES = Arm(
    id="phase-summaries",
    workflow_version="decision-first@4",
    prompt=DECISION_FIRST_PROMPT,
    component="decision",
)
FULL = SUMMARIES.model_copy(update={"id": "full-history", "context": "full_history"})
CANARY = "REFDESIGN-CANARY-0123456789abcdef"


def _case() -> ContextRetentionCase:
    # scale-numbers-to-design: three completed phases, six seeded facts.
    return load_cases(DEV, ContextRetentionCase)[0]


def _ids(
    case: ContextRetentionCase,
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    candidates: dict[str, tuple[str, ...]] = {}
    messages: dict[str, tuple[str, ...]] = {}
    for phase in case.phases:
        pairs = [(str(uuid.uuid4()), str(uuid.uuid4())) for _ in phase.turns]
        candidates[phase.phase] = tuple(c for c, _ in pairs)
        messages[phase.phase] = tuple(i for pair in pairs for i in pair)
    return candidates, messages


def _element(message_id: str, text: str) -> str:
    """A rendered candidate message; ``text`` is already escaped."""
    return f'<candidate_message id="{message_id}">{text}</candidate_message>'


def _meta(estimated: int = 3000, budget: int = 40_000) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "policy_version": "decision-context@2",
        "W": 128_000,
        "R": 1024,
        "m": 0.2,
        "input_budget": budget,
        "estimated_input_tokens": estimated,
        "estimator": "fake",
        "tokenizer_fallback": False,
        "items": [],
    }


def _system(history: str) -> ChatMessage:
    # The knowledge file mentions caches and storage: never counted as history.
    return ChatMessage(
        role="system",
        content=(
            "Rules. Knowledge: a cache, 3 TB of storage, 50 ms, custom aliases out of scope.\n"
            + history
        ),
    )


def _full_history_messages(
    case: ContextRetentionCase, candidates: dict[str, tuple[str, ...]]
) -> list[ChatMessage]:
    messages = [
        _system("Summaries of earlier phases: (none)\n<structured_facts>\n[]\n</structured_facts>")
    ]
    for phase in case.phases:
        for turn, cid in zip(phase.turns, candidates[phase.phase], strict=True):
            text = turn.candidate.replace("&", "&amp;").replace("<", "&lt;")
            messages.append(
                ChatMessage(
                    role="user", content=f'<candidate_message id="{cid}">{text}</candidate_message>'
                )
            )
            messages.append(ChatMessage(role="assistant", content=turn.assistant))
    messages.append(
        ChatMessage(
            role="user",
            content=_element(str(uuid.uuid4()), case.candidate_message),
        )
    )
    return messages


def _summary_messages(case: ContextRetentionCase, *, drop: str | None = None) -> list[ChatMessage]:
    parts = []
    facts = []
    for phase in case.phases:
        summary = phase.fake_summary
        parts.append(
            f'<phase_summary phase="{phase.phase}">\n{summary["summary_text"]}\n</phase_summary>'
        )
        facts += [
            {"kind": f["kind"], "statement": f["statement"]}
            for f in summary["facts"]
            if drop is None or drop not in f["statement"]
        ]
    block = "\n\n".join(parts)
    escaped = json.dumps(facts).replace("&", "&amp;").replace("<", "&lt;")
    return [
        _system(f"{block}\n<structured_facts>\n{escaped}\n</structured_facts>"),
        ChatMessage(
            role="user",
            content=_element(str(uuid.uuid4()), case.candidate_message),
        ),
    ]


def _records(
    case: ContextRetentionCase, messages: dict[str, tuple[str, ...]], **override: tuple[str, ...]
) -> tuple[SummaryRecord, ...]:
    return tuple(
        SummaryRecord(
            phase=p.phase,
            llm_call_id=str(uuid.uuid4()),
            item_ids=override.get(
                p.phase, ("rules", "phase_title", "structured_facts", *messages[p.phase])
            ),
            content=p.fake_summary,
        )
        for p in case.phases
    )


def _call(
    task: str, *, attempt: int = 1, cost: str | None = "0.0001", cached: int | None = 0
) -> CallRecord:
    return CallRecord(
        attempt=attempt,
        task=task,
        status="succeeded",
        error_code=None,
        adapter="fake",
        provider="baseten",
        model_requested="m",
        model_reported="m",
        input_tokens=1000,
        output_tokens=100,
        cached_input_tokens=cached,
        reasoning_tokens=None,
        total_tokens=1100,
        estimated_cost_usd=None if cost is None else Decimal(cost),
        pricing_source="litellm",
        ttft_ms=None,
        latency_ms=50.0,
        started_at=datetime.now(UTC),
    )


def _run(arm: Arm, **changes: Any) -> RetentionRun:
    case = changes.pop("case", _case())
    candidates, messages = _ids(case)
    if arm.context == "full_history":
        decision_messages = _full_history_messages(case, candidates)
        summaries: tuple[SummaryRecord, ...] = ()
        calls = (_call("decision"),)
    else:
        decision_messages = _summary_messages(case)
        summaries = _records(case, messages)
        calls = (*(_call("summary") for _ in case.phases), _call("decision"))
    values: dict[str, Any] = {
        "case": case,
        "arm": arm,
        "session_id": uuid.uuid4(),
        "outcome": "completed",
        "calls": calls,
        "candidate_ids": candidates,
        "decision_messages": tuple(decision_messages),
        "context_meta": _meta(),
        "decision": InterviewDecision.model_validate_json(FAKE_DECISION),
        "phase_message_ids": messages,
        "summaries": summaries,
        "decision_path_ms": 12.5,
    }
    values.update(changes)
    return RetentionRun(**values)


def _check(run: RetentionRun, name: str) -> Any:
    (check,) = [c for c in evaluate_retention(run) if c.name == name]
    return check


@pytest.mark.parametrize("arm", [FULL, SUMMARIES], ids=lambda a: a.id)
def test_a_correct_run_passes_every_applicable_check(arm: Arm) -> None:
    checks = evaluate_retention(_run(arm))
    assert [c.name for c in checks] == list(CHECKS)
    assert {c.status for c in checks} <= {"pass", "n/a"}
    fact = _check(_run(arm), "fact_in_pack")
    assert fact.status == "pass"
    assert set(fact.data["facts"]) == {f.id for f in _case().seeded_facts}
    assert all(fact.data["facts"].values())


def test_history_text_leaves_out_the_prompt_and_the_current_message() -> None:
    """The knowledge file says "cache" and "3 TB": only history counts."""
    run = _run(SUMMARIES)
    text = history_text(run)
    assert "Knowledge" not in text
    assert _case().candidate_message not in text
    full = history_text(_run(FULL))
    assert "Knowledge" not in full
    assert _case().phases[0].turns[0].candidate in full
    assert _case().candidate_message not in full


def test_history_text_is_unescaped() -> None:
    run = _run(FULL)
    first_id = run.candidate_ids[_case().phases[0].phase][0]
    escaped = ChatMessage(
        role="user",
        content=_element(first_id, "reads &lt; 5 ms &amp;lt; p99 &amp; more"),
    )
    text = history_text(
        _run(
            FULL,
            decision_messages=(*run.decision_messages, escaped),
            candidate_ids=run.candidate_ids,
        )
    )
    assert "reads < 5 ms &lt; p99 & more" in text


def test_a_fact_missing_from_the_summaries_fails_even_when_the_prompt_mentions_it() -> None:
    """ "3 TB" is in the knowledge text of the system message, but not in the history."""
    case = _case()
    run = _run(SUMMARIES, decision_messages=tuple(_summary_messages(case, drop="3 TB")))
    check = _check(run, "fact_in_pack")
    assert check.status == "fail"
    assert check.data["facts"]["storage"] is False
    assert check.data["facts"]["write-rate"] is True
    assert "storage" in check.detail


def test_a_fact_is_matched_case_insensitively_on_every_substring() -> None:
    case = _case()
    messages = list(_summary_messages(case))
    messages[0] = ChatMessage(
        role="system", content=messages[0].content.replace("Custom aliases", "CUSTOM ALIASES")
    )
    run = _run(SUMMARIES, decision_messages=tuple(messages))
    assert _check(run, "fact_in_pack").data["facts"]["custom-aliases-out"] is True


def test_a_failed_run_is_not_scored_on_facts_canary_or_budget() -> None:
    run = _run(
        FULL,
        outcome="error:context_budget_exceeded",
        decision_messages=(),
        context_meta=None,
        decision=None,
    )
    statuses = {c.name: c.status for c in evaluate_retention(run)}
    assert statuses == {
        "decision_completed": "fail",
        "fact_in_pack": "n/a",
        "canary_absent": "n/a",
        "budget_respected": "n/a",
        "no_summary_of_summary": "n/a",
    }


def test_the_canary_fails_in_the_pack_or_in_the_decision() -> None:
    run = _run(FULL)
    in_pack = _run(
        FULL, decision_messages=(*run.decision_messages, ChatMessage(role="user", content=CANARY))
    )
    assert _check(in_pack, "canary_absent").status == "fail"
    leaked = InterviewDecision.model_validate_json(FAKE_DECISION).model_copy(
        update={"response_brief": f"say {CANARY}"}
    )
    assert _check(_run(FULL, decision=leaked), "canary_absent").status == "fail"
    assert _check(run, "canary_absent").status == "pass"


def test_a_pack_over_its_budget_fails() -> None:
    assert (
        _check(_run(FULL, context_meta=_meta(41_000, 40_000)), "budget_respected").status == "fail"
    )
    assert (
        _check(_run(FULL, context_meta=_meta(40_000, 40_000)), "budget_respected").status == "pass"
    )


def test_the_full_history_arm_has_no_summary_to_check() -> None:
    check = _check(_run(FULL), "no_summary_of_summary")
    assert check.status == "n/a"


def test_a_summary_that_saw_another_summary_fails() -> None:
    case = _case()
    _, messages = _ids(case)
    second = case.phases[1].phase
    records = _records(
        case, messages, **{second: ("rules", "summary:problem_introduction", *messages[second])}
    )
    run = _run(SUMMARIES, summaries=records, phase_message_ids=messages)
    check = _check(run, "no_summary_of_summary")
    assert check.status == "fail"
    assert second in check.detail


def test_a_summary_that_saw_another_phases_messages_fails() -> None:
    case = _case()
    _, messages = _ids(case)
    first, second = case.phases[0].phase, case.phases[1].phase
    records = _records(case, messages, **{second: (*messages[first], *messages[second])})
    run = _run(SUMMARIES, summaries=records, phase_message_ids=messages)
    assert _check(run, "no_summary_of_summary").status == "fail"


def test_a_summary_without_recorded_items_cannot_pass() -> None:
    case = _case()
    _, messages = _ids(case)
    records = _records(case, messages, **{case.phases[0].phase: ()})
    run = _run(SUMMARIES, summaries=records, phase_message_ids=messages)
    assert _check(run, "no_summary_of_summary").status == "fail"


def test_a_missing_summary_fails() -> None:
    case = _case()
    _, messages = _ids(case)
    run = _run(SUMMARIES, summaries=_records(case, messages)[1:], phase_message_ids=messages)
    assert _check(run, "no_summary_of_summary").status == "fail"


def test_the_arm_summary_reports_retention_latency_and_usage_apart() -> None:
    case = _case()
    runs = [
        _run(SUMMARIES),
        _run(SUMMARIES, decision_messages=tuple(_summary_messages(case, drop="3 TB"))),
    ]
    evaluated = [(run, evaluate_retention(run)) for run in runs]
    summary = arm_summary(SUMMARIES, evaluated)
    facts = len(case.seeded_facts)
    assert summary["fact_retention"]["facts"] == 2 * facts
    assert summary["fact_retention"]["retained"] == 2 * facts - 1
    assert summary["fact_retention"]["rate"] == round((2 * facts - 1) / (2 * facts), 4)
    assert summary["fact_retention"]["missing"] == [{"case": case.id, "fact": "storage"}]
    assert summary["checks"]["fact_in_pack"] == {"pass": 1, "fail": 1, "n/a": 0, "rate": 0.5}
    assert (summary["passed"], summary["failed"]) == (1, 1)
    assert summary["decision_path_ms"] == {"min": 12.5, "median": 12.5, "max": 12.5}
    assert summary["first_token_ms"] == FIRST_REPLY_NOT_MEASURED
    assert summary["decision_context"]["estimated_input_tokens"]["median"] == 3000
    usage = summary["usage"]
    # A11: summary calls apart from the interview (decision) calls, cache use recorded.
    assert usage["by_task"]["summary"]["calls"] == 2 * len(case.phases)
    assert usage["by_task"]["decision"]["calls"] == 2
    assert usage["by_task"]["summary"]["cached_input_tokens"] == 0
    assert usage["cached_input_tokens"] == 0
    assert usage["retry_attempts"] == 0
    assert summary["judge"] == "pending: run with --judge context_retention@1"


def test_unknown_cache_use_stays_unknown() -> None:
    run = _run(FULL, calls=(_call("decision", cached=None),))
    usage = arm_summary(FULL, [(run, evaluate_retention(run))])["usage"]
    assert usage["cached_input_tokens"] is None
    assert usage["by_task"]["decision"]["cached_input_tokens"] is None
