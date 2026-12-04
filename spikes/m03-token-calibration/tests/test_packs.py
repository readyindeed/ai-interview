"""The synthetic pack set: fixed, synthetic, and whole within every budget (REA-36)."""

import json

import pytest
from app.content.loader import CANARY_PATTERN
from app.context.limits import TASK_INPUT_CAPS

from spike.estimates import estimate
from spike.packs import CONVERSATION_FILE, PACK_SET_FILE, build_pack, load_pack_set
from spike.targets import DEFAULT_TARGETS

SIZES = ("short", "medium", "long")


def test_the_set_is_short_medium_and_long_per_budgeted_task() -> None:
    specs = load_pack_set()
    assert [spec.id for spec in specs] == [
        f"{task}-{size}" for task in TASK_INPUT_CAPS for size in SIZES
    ]


def test_a_pack_is_the_same_on_every_build() -> None:
    for spec in load_pack_set():
        assert build_pack(spec) == build_pack(spec)


def test_every_message_is_text_from_the_synthetic_conversation() -> None:
    data = json.loads(CONVERSATION_FILE.read_text(encoding="utf-8"))
    texts = {
        text
        for phase in data["phases"].values()
        for exchange in phase["exchanges"]
        for text in (exchange["assistant"], exchange["candidate"])
    }
    for spec in load_pack_set():
        pack = build_pack(spec)
        messages = [item for item in pack.items if item.role in ("user", "assistant")]
        assert len(messages) == spec.messages
        assert {item.content for item in messages} <= texts
        # The current candidate message is last, as in a real turn.
        assert messages[-1].role == "user"


@pytest.mark.parametrize("target", DEFAULT_TARGETS, ids=lambda t: t.provider)
async def test_every_pack_fits_whole_and_sizes_grow(target: object) -> None:
    results = {spec.id: await estimate(target, spec) for spec in load_pack_set()}  # type: ignore[arg-type]
    for result in results.values():
        # No compression ran: the estimate is the whole pack's.
        assert result.actions == {"kept"}
        assert result.estimated_input_tokens <= result.input_budget
    for task, cap in TASK_INPUT_CAPS.items():
        short, medium, long = (results[f"{task}-{size}"].estimated_input_tokens for size in SIZES)
        assert short < medium < long
        # "Long" is close to the cap the app would apply.
        assert long >= cap * 0.7


async def test_no_rendered_pack_carries_the_reference_design_canary() -> None:
    target = DEFAULT_TARGETS[0]
    for spec in load_pack_set():
        result = await estimate(target, spec)
        for message in result.messages:
            assert CANARY_PATTERN.search(message.content) is None


def test_the_data_files_live_in_the_spike() -> None:
    assert PACK_SET_FILE.parent.name == "data"
    assert CONVERSATION_FILE.parent == PACK_SET_FILE.parent
