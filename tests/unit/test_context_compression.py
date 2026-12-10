"""The D10 compression order (M03 D10, D13, D14).

The pack below is sized so that each step frees a known number of tokens. The
counter counts one token per character of each message's content and the
renderer makes one message per item, so every number is exact:

=======================  ======  =====================================
Item                     Tokens  Step
=======================  ======  =====================================
P0 rules                 100     never
P1 knowledge             100     never
P5 hint                  100     1: dropped
P4 other-phase knowledge 100     2: dropped
P3 two summaries         2000    3: condensed to 300 characters each
P2 11 messages + P0 one  600     4: the 4 oldest elided, marker added
=======================  ======  =====================================

Total 3000. After step 1: 2900; step 2: 2800; step 3: 1400; step 4: 1227
(1400 - 4 * 50 + the 27-character marker).
"""

import uuid

import pytest
import structlog

from app.context.budget import Budget, GatewayTokenCounter, compute_budget
from app.context.compression import ELISION_MARKER_ID, FittedPack, fit_pack
from app.context.models import ContextItem, ContextPack, Priority, Role
from app.context.ports import TokenEstimate
from app.interview.workflow.prompts import render_pack
from app.llm.contracts import ChatMessage, ModelConfig
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter
from app.llm.gateway import LlmGateway
from tests.unit import test_context_summaries as summaries_test

P0, P1, P2, P3, P4, P5 = (Priority(n) for n in range(6))
MODEL = "fast-model"


class CharCounter:
    """One token per character of content; no role overhead."""

    def __init__(self) -> None:
        self.calls = 0

    async def count(self, *, model: str, messages: list[ChatMessage]) -> TokenEstimate:
        assert model == MODEL
        self.calls += 1
        return TokenEstimate(
            tokens=sum(len(m.content) for m in messages),
            estimator="litellm_local",
            tokenizer_fallback=False,
        )


def render(pack: ContextPack) -> list[ChatMessage]:
    return [ChatMessage(role=item.role, content=item.content) for item in pack.items]


def item(
    item_id: str,
    priority: Priority,
    content: str,
    *,
    role: Role = "system",
    source: str = "test",
    trusted: bool = True,
) -> ContextItem:
    return ContextItem(
        id=item_id,
        priority=priority,
        role=role,
        content=content,
        trusted=trusted,
        source=source,
    )


def message_id(n: int) -> str:
    return str(uuid.UUID(int=n))


def messages(count: int = 12) -> list[ContextItem]:
    """``count`` current-phase messages of 50 characters; the last is the P0 current one."""
    out = []
    for n in range(1, count + 1):
        role: Role = "user" if n % 2 == 0 else "assistant"
        if n == count:
            role = "user"
        out.append(
            item(
                message_id(n),
                P0 if n == count else P2,
                f"{n:02d}" + "m" * 48,
                role=role,
                source="current_phase_messages",
                trusted=False,
            )
        )
    return out


def make_pack(*, rules: int = 100, task: str = "decision") -> ContextPack:
    return ContextPack(
        task=task,
        policy_version="decision-context@1",
        items=(
            item("rules", P0, "r" * rules),
            item("knowledge", P1, "k" * 100),
            item("hint", P5, "h" * 100),
            item("other_knowledge", P4, "o" * 100),
            item("summary:a", P3, "a" * 1000, trusted=False),
            item("summary:b", P3, "b" * 1000, trusted=False),
            *messages(),
        ),
    )


def budget(input_budget: int, task: str = "decision") -> Budget:
    return Budget(task=task, provider="openai", W=200_000, R=1024, m=0.1, input_budget=input_budget)  # type: ignore[arg-type]


async def fit(input_budget: int, pack: ContextPack | None = None) -> FittedPack:
    return await fit_pack(
        pack or make_pack(),
        budget=budget(input_budget),
        model=MODEL,
        counter=CharCounter(),
        render=render,
    )


def actions(fitted: FittedPack) -> dict[str, str]:
    return {entry.item_id: entry.action for entry in fitted.meta.items}


def by_priority(fitted: FittedPack, priority: Priority) -> set[str]:
    original = {i.id: i.priority for i in make_pack().items}
    return {a for i, a in actions(fitted).items() if original.get(i) == priority}


# --- The order, and the stop at the first fit ------------------------------------------


async def test_a_pack_that_fits_is_sent_unchanged() -> None:
    fitted = await fit(3000)
    assert fitted.pack == make_pack()
    assert set(actions(fitted).values()) == {"kept"}
    assert fitted.meta.estimated_input_tokens == 3000


async def test_p5_is_dropped_first_and_nothing_else_is_touched() -> None:
    fitted = await fit(2999)
    assert actions(fitted)["hint"] == "dropped"
    assert {a for i, a in actions(fitted).items() if i != "hint"} == {"kept"}
    assert fitted.meta.estimated_input_tokens == 2900


async def test_p4_is_dropped_only_after_p5() -> None:
    fitted = await fit(2850)
    assert (actions(fitted)["hint"], actions(fitted)["other_knowledge"]) == ("dropped", "dropped")
    assert by_priority(fitted, P3) == {"kept"}
    assert by_priority(fitted, P2) == {"kept"}
    assert fitted.meta.estimated_input_tokens == 2800


async def test_p3_is_condensed_only_after_p4_and_p2_stays_verbatim() -> None:
    fitted = await fit(2000)
    assert by_priority(fitted, P3) == {"condensed"}
    assert by_priority(fitted, P2) == {"kept"}
    assert fitted.pack.item("summary:a").content == "a" * 300
    assert fitted.pack.item("summary:b").content == "b" * 300
    assert fitted.meta.estimated_input_tokens == 1400


async def test_p2_is_elided_last_keeping_the_last_eight_messages() -> None:
    fitted = await fit(1300)
    elided = [message_id(n) for n in range(1, 5)]
    kept = [message_id(n) for n in range(5, 13)]
    assert [i for i, a in actions(fitted).items() if a == "elided"] == elided
    transcript = [i for i in fitted.pack.items if i.role != "system"]
    assert [i.id for i in transcript] == [ELISION_MARKER_ID, *kept]
    originals = {i.id: i for i in make_pack().items}
    assert all(i == originals[i.id] for i in transcript[1:])  # verbatim
    assert fitted.meta.estimated_input_tokens == 1227


async def test_the_marker_states_the_exact_number_of_elided_messages() -> None:
    fitted = await fit(1300)
    marker = fitted.pack.item(ELISION_MARKER_ID)
    assert marker.content == "[4 earlier messages elided]"
    assert (marker.role, marker.priority, marker.trusted) == ("assistant", P2, True)
    # Twenty messages: twelve elided.
    pack = make_pack().model_copy(update={"items": (*make_pack().items[:6], *messages(20))})
    many = await fit(1500, pack)
    assert many.pack.item(ELISION_MARKER_ID).content == "[12 earlier messages elided]"
    assert list(actions(many).values()).count("elided") == 12


async def test_compression_stops_at_the_first_fit_with_no_extra_count() -> None:
    counter = CharCounter()
    await fit_pack(make_pack(), budget=budget(2999), model=MODEL, counter=counter, render=render)
    no_step = CharCounter()
    await fit_pack(make_pack(), budget=budget(3000), model=MODEL, counter=no_step, render=render)
    # One count of the whole pack per step taken: two (before and after P5) vs one.
    item_counts = len(make_pack().items)
    assert counter.calls - item_counts == 2
    assert no_step.calls - item_counts == 1


# --- What is never compressed ------------------------------------------------------------


@pytest.mark.parametrize("input_budget", [3000, 2999, 2850, 2000, 1300])
async def test_p0_and_p1_items_are_byte_identical_in_every_pack(input_budget: int) -> None:
    fitted = await fit(input_budget)
    essential = [i for i in make_pack().items if i.priority <= P1]
    for original in essential:
        sent = fitted.pack.item(original.id)
        assert sent == original
        assert sent.content.encode("utf-8") == original.content.encode("utf-8")


async def test_an_essential_message_outside_the_last_eight_is_never_elided() -> None:
    items = list(make_pack().items)
    index = next(n for n, i in enumerate(items) if i.id == message_id(1))
    essential = items[index].model_copy(update={"priority": P0})
    items[index] = essential
    pack = make_pack().model_copy(update={"items": tuple(items)})
    fitted = await fit(1300, pack)
    assert fitted.pack.item(message_id(1)) == essential
    assert actions(fitted)[message_id(1)] == "kept"
    assert fitted.pack.item(ELISION_MARKER_ID).content == "[3 earlier messages elided]"
    assert [i for i, a in actions(fitted).items() if a == "elided"] == [
        message_id(n) for n in range(2, 5)
    ]


# --- Failure ----------------------------------------------------------------------------


async def test_essential_context_that_cannot_fit_is_context_budget_exceeded() -> None:
    with structlog.testing.capture_logs() as logs, pytest.raises(LlmError) as raised:
        await fit(1200)
    assert raised.value.code == "context_budget_exceeded"
    assert raised.value.retryable is False
    (event,) = [e for e in logs if e["event"] == "context_budget_exceeded"]
    # Not ``estimated_input_tokens``: the M00 redaction masks keys with ``token`` (REA-31).
    assert event["estimated_input"] == 1227
    assert event["input_budget"] == 1200


async def test_every_log_line_carries_the_callers_ids_and_no_masked_key() -> None:
    """REA-31: ``context_assembled`` and ``context_compressed`` are correlated by
    the caller's ids, and none of their numbers sits under a key the M00
    redaction masks."""
    ids = {"session_id": "s-1", "turn_id": "t-1", "attempt": 2}
    with structlog.testing.capture_logs() as logs:
        await fit_pack(
            make_pack(),
            budget=budget(1300),
            model=MODEL,
            counter=CharCounter(),
            render=render,
            log_context=ids,
        )
    events = {e["event"]: e for e in logs}
    assert set(events) == {"context_compressed", "context_assembled"}
    for event in events.values():
        assert {k: event[k] for k in ids} == ids
        assert [key for key in event if "token" in key] == []
    assembled = events["context_assembled"]
    assert (assembled["task"], assembled["input_budget"], assembled["compressed"]) == (
        "decision",
        1300,
        True,
    )
    assert assembled["estimated_input"] <= 1300
    assert events["context_compressed"]["elided"] == 4


async def test_an_oversized_p0_pack_fails_and_is_never_truncated() -> None:
    pack = make_pack(rules=5000)
    with pytest.raises(LlmError) as raised:
        await fit(4000, pack)
    assert raised.value.code == "context_budget_exceeded"
    assert pack.item("rules").content == "r" * 5000  # the input pack is unchanged


async def test_a_pack_for_another_task_is_refused() -> None:
    with pytest.raises(ValueError):
        await fit_pack(
            make_pack(task="response"),
            budget=budget(3000),
            model=MODEL,
            counter=CharCounter(),
            render=render,
        )


# --- The record (D13) -------------------------------------------------------------------


async def test_context_meta_records_every_item_and_the_budget() -> None:
    fitted = await fit(1300)
    meta = fitted.meta
    assert (meta.policy_version, meta.W, meta.R, meta.m, meta.input_budget) == (
        "decision-context@1",
        200_000,
        1024,
        0.1,
        1300,
    )
    assert (meta.estimator, meta.tokenizer_fallback) == ("litellm_local", False)
    recorded = [entry.item_id for entry in meta.items]
    original = [i.id for i in make_pack().items]
    # Every input item, plus the marker right before the first elided message.
    assert [i for i in recorded if i != ELISION_MARKER_ID] == original
    assert recorded.index(ELISION_MARKER_ID) == recorded.index(message_id(1)) - 1
    tokens = {entry.item_id: (entry.tokens, entry.action, entry.priority) for entry in meta.items}
    assert tokens["hint"] == (100, "dropped", P5)  # what was removed
    assert tokens["other_knowledge"] == (100, "dropped", P4)
    assert tokens["summary:a"] == (300, "condensed", P3)  # what is sent
    assert tokens[message_id(1)] == (50, "elided", P2)
    assert tokens[ELISION_MARKER_ID] == (27, "kept", P2)
    assert tokens["rules"] == (100, "kept", P0)


async def test_a_compressed_pack_logs_context_compressed_without_content() -> None:
    with structlog.testing.capture_logs() as logs:
        await fit(1300)
    (event,) = [e for e in logs if e["event"] == "context_compressed"]
    assert event["task"] == "decision"
    assert event["policy_version"] == "decision-context@1"
    assert (event["dropped"], event["condensed"], event["elided"]) == (2, 2, 4)
    assert (event["input_budget"], event["estimated_input"]) == (1300, 1227)
    assert "aaaa" not in str(event) and "mmmm" not in str(event)


async def test_a_pack_that_fits_logs_no_compression() -> None:
    with structlog.testing.capture_logs() as logs:
        await fit(3000)
    assert [e for e in logs if e["event"] == "context_compressed"] == []


async def test_the_result_is_deterministic() -> None:
    first = await fit(1300)
    second = await fit(1300)
    assert first == second
    assert first.meta.model_dump_json() == second.meta.model_dump_json()


# --- With the real renderer and the gateway's counter -------------------------------------


async def test_a_real_summary_pack_fits_its_budget_through_the_gateway() -> None:
    models = ModelConfig(fast=MODEL, balanced="b", quality="q")
    gateway = LlmGateway("openai", FakeLlmAdapter("openai", script=[]), model_config=models)
    pack = summaries_test.pack()
    window = gateway.model_window(MODEL)
    summary_budget = compute_budget(
        task="summary", provider="openai", window=window, configured_max_input_tokens=None
    )
    fitted = await fit_pack(
        pack,
        budget=summary_budget,
        model=MODEL,
        counter=GatewayTokenCounter(gateway),
        render=render_pack,
    )
    assert fitted.pack == pack
    assert fitted.messages == render_pack(pack)
    assert fitted.meta.estimator == "fake"
    assert [e.item_id for e in fitted.meta.items] == [i.id for i in pack.items]
    assert 0 < fitted.meta.estimated_input_tokens <= summary_budget.input_budget


# --- The tool reservation (M05 D15; REA-80) ------------------------------------------------


async def test_a_reservation_fits_the_pack_into_the_budget_minus_the_reserved_tokens() -> None:
    """The first decision step of a tool phase holds back room for the tool
    messages that later steps add: the pack must fit ``input_budget - reserved``."""
    fitted = await fit_pack(
        make_pack(),
        budget=budget(3100),
        model=MODEL,
        counter=CharCounter(),
        render=render,
        reserved_tokens=101,
    )
    assert actions(fitted)["hint"] == "dropped"  # 3000 > 3100 - 101
    assert fitted.meta.estimated_input_tokens == 2900
    assert (fitted.meta.input_budget, fitted.meta.reserved_tokens) == (3100, 101)
    assert fitted.meta.model_dump(mode="json")["reserved_tokens"] == 101


async def test_essential_context_that_fits_only_without_the_reservation_is_refused() -> None:
    with pytest.raises(LlmError) as raised:
        await fit_pack(
            make_pack(),
            budget=budget(1300),
            model=MODEL,
            counter=CharCounter(),
            render=render,
            reserved_tokens=1300,
        )
    assert raised.value.code == "context_budget_exceeded"


async def test_without_a_reservation_the_record_keeps_its_m03_shape() -> None:
    fitted = await fit(3000)
    assert fitted.meta.reserved_tokens == 0
    assert "reserved_tokens" not in fitted.meta.model_dump(mode="json")
