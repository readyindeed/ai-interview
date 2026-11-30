"""Paid smoke against the real Baseten Model API. Runs only when approved.

    uv run --locked python -m spike.live_probe --models <slug> [<slug> ...]
    uv run --locked python -m spike.live_probe --allow-paid --models <slug> ...

Without ``--allow-paid`` it prints the plan and exits. With it, it needs
``APP_BASETEN_API_KEY`` in the environment (never ``BASETEN_API_KEY``) and an
interactive ``yes`` after showing the models and the number of calls. Every
paid run needs explicit developer approval first (AGENTS.md §2, M01 D12).

Each call is a short neutral prompt with ``max_tokens=1024``. The results file
under ``results/`` (gitignored) holds timings, usage, finish reasons and cost
estimates only: no answer text, no provider error text, no key.
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import Any, TextIO

from spike.offline_env import apply_offline_env

apply_offline_env()  # before litellm is imported below

from spike.candidates import CANDIDATES, find  # noqa: E402
from spike.client_probe import StreamSummary, probe_stream  # noqa: E402
from spike.model_map import MapFacts, inspect_model  # noqa: E402

BASETEN_MODEL_API_BASE = "https://inference.baseten.co/v1"
KEY_VARIABLE = "APP_BASETEN_API_KEY"
MAX_TOKENS = 1024  # M01 D11 max_output_tokens
RESULTS_DIR = Path(__file__).resolve().parents[1] / "results"

PROMPT = "In two short sentences, explain why a web server might cache responses."
SYSTEM = "You are a concise assistant."

CHOICE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "choice",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "answer": {"type": "string"},
                "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
            },
            "required": ["answer", "confidence"],
            "additionalProperties": False,
        },
    },
}

# REA-16 (M02): the shape of the M02 decision, small. Asks whether a strict
# schema on Baseten holds nested lists, closed enums, a nullable field and
# integer enums, and whether maxLength / maxItems are enforced. The limits are
# low on purpose: a two-sentence note is longer than 40 characters, so an
# unenforced maxLength shows up as within_limits = false.
NOTE_MAX_CHARS = 40
MAX_UPDATES = 2
INTENTS = ("answer", "candidate_question", "off_topic")
ACTIONS = ("ask_question", "give_hint", "advance_phase")
STATUSES = ("met", "partial", "not_met")
DECISION_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "decision",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "intent": {"type": "string", "enum": list(INTENTS)},
                "proposed_action": {"type": "string", "enum": list(ACTIONS)},
                "coverage_updates": {
                    "type": "array",
                    "maxItems": MAX_UPDATES,
                    "items": {
                        "type": "object",
                        "properties": {
                            "item_id": {"type": "string"},
                            "status": {"type": "string", "enum": list(STATUSES)},
                            "evidence_message_ids": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["item_id", "status", "evidence_message_ids"],
                        "additionalProperties": False,
                    },
                },
                "focus_item_id": {"type": ["string", "null"]},
                "hint_level": {"type": "integer", "enum": [0, 1, 2]},
                "note": {"type": "string", "maxLength": NOTE_MAX_CHARS},
            },
            "required": [
                "intent",
                "proposed_action",
                "coverage_updates",
                "focus_item_id",
                "hint_level",
                "note",
            ],
            "additionalProperties": False,
        },
    },
}

LOOKUP_TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_cache_ttl",
        "description": "Return a typical cache TTL in seconds for a kind of web content.",
        "parameters": {
            "type": "object",
            "properties": {"content_kind": {"type": "string"}},
            "required": ["content_kind"],
            "additionalProperties": False,
        },
    },
}

# kind → extra request parameters. Five calls per model.
CALL_KINDS: dict[str, dict[str, Any]] = {
    # Default reasoning: does reasoning eat the 1024-token budget, and how
    # long until the first chunk and the first answer text?
    "text_default": {},
    # The same with reasoning turned down as far as the model allows.
    "text_reasoning_none": {"reasoning_effort": "none"},
    # Structured output: does the answer parse and match the schema?
    "json_schema": {"response_format": CHOICE_SCHEMA},
    # Tool calling with parallel calls disabled (needs allowed_openai_params,
    # finding L4). The tool is forced: with "auto" the 2026-11-29 run got a
    # text answer and no tool call.
    "tool_no_parallel": {
        "tools": [LOOKUP_TOOL],
        "tool_choice": {"type": "function", "function": {"name": "lookup_cache_ttl"}},
        "parallel_tool_calls": False,
        "allowed_openai_params": ["parallel_tool_calls"],
    },
    # REA-16: a decision-shaped strict schema with maxLength and maxItems.
    "decision_schema": {"response_format": DECISION_SCHEMA},
}


def _messages() -> list[dict[str, str]]:
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": PROMPT}]


def _json_matches_schema(text: str) -> bool | None:
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return (
        isinstance(value, dict)
        and set(value) == {"answer", "confidence"}
        and isinstance(value["answer"], str)
        and value["confidence"] in {"low", "medium", "high"}
    )


def _update_ok(update: object) -> bool:
    return (
        isinstance(update, dict)
        and set(update) == {"item_id", "status", "evidence_message_ids"}
        and isinstance(update["item_id"], str)
        and update["status"] in STATUSES
        and isinstance(update["evidence_message_ids"], list)
        and all(isinstance(i, str) for i in update["evidence_message_ids"])
    )


def _decision_check(text: str) -> dict[str, Any] | None:
    """Shape and limits of a decision answer: booleans and counts, never its text."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        return {
            "parses": False,
            "matches_shape": False,
            "within_limits": None,
            "note_chars": None,
            "update_count": None,
        }
    updates = value.get("coverage_updates")
    note = value.get("note")
    hint = value.get("hint_level")
    shape = (
        set(value)
        == {"intent", "proposed_action", "coverage_updates", "focus_item_id", "hint_level", "note"}
        and value["intent"] in INTENTS
        and value["proposed_action"] in ACTIONS
        and isinstance(updates, list)
        and all(_update_ok(u) for u in updates)
        and (value["focus_item_id"] is None or isinstance(value["focus_item_id"], str))
        and type(hint) is int
        and hint in (0, 1, 2)
        and isinstance(note, str)
    )
    note_chars = len(note) if isinstance(note, str) else None
    update_count = len(updates) if isinstance(updates, list) else None
    within = (
        None
        if note_chars is None or update_count is None
        else note_chars <= NOTE_MAX_CHARS and update_count <= MAX_UPDATES
    )
    return {
        "parses": True,
        "matches_shape": shape,
        "within_limits": within,
        "note_chars": note_chars,
        "update_count": update_count,
    }


def _tool_args_valid(calls: list[tuple[str, str]]) -> bool | None:
    if not calls:
        return None
    try:
        return all(
            name == "lookup_cache_ttl" and isinstance(json.loads(args).get("content_kind"), str)
            for name, args in calls
        )
    except ValueError, AttributeError:
        return False


def _cost(facts: MapFacts, summary: StreamSummary) -> Decimal | None:
    """List-price estimate from provider usage only; anything else stays unknown."""
    u = summary.usage
    if summary.error is not None or u is None or summary.usage_source != "provider":
        return None
    if u.input_tokens is None or u.output_tokens is None:
        return None
    return facts.estimate_cost_usd(
        u.input_tokens, u.output_tokens, cached_input_tokens=u.cached_input_tokens or 0
    )


def _row(slug: str, kind: str, summary: StreamSummary) -> dict[str, Any]:
    facts = inspect_model(f"baseten/{slug}")
    usage = asdict(summary.usage) if summary.usage is not None else None
    cost = _cost(facts, summary)
    return {
        "model": slug,
        "kind": kind,
        "error": summary.error,
        "first_chunk_ms": summary.first_chunk_ms,
        "first_content_ms": summary.first_content_ms,
        "total_ms": summary.total_ms,
        "chunk_count": summary.chunk_count,
        "content_chars": summary.content_chars,
        "reasoning_chars": summary.reasoning_chars,
        "finish_reason": summary.finish_reason,
        "usage": usage,
        "usage_source": summary.usage_source,
        "tool_choice": CALL_KINDS[kind].get("tool_choice"),
        "estimated_cost_usd": str(cost) if cost is not None else None,
        "json_matches_schema": _json_matches_schema(summary.content)
        if kind == "json_schema"
        else None,
        "decision_check": _decision_check(summary.content) if kind == "decision_schema" else None,
        "tool_call_count": len(summary.tool_calls),
        "tool_args_valid": _tool_args_valid(summary.tool_calls),
    }


def _plan_text(slugs: list[str]) -> str:
    calls = len(slugs) * len(CALL_KINDS)
    lines = [f"Baseten paid smoke: {len(slugs)} model(s), {calls} calls, max_tokens={MAX_TOKENS}."]
    for slug in slugs:
        lines.append(f"  - {slug}: {', '.join(CALL_KINDS)}")
        candidate = find(slug)
        if candidate is not None and candidate.deprecation is not None:
            lines.append(
                f"    deprecated: inactive after {candidate.deprecation.inactive_after}, "
                f"replacement {candidate.deprecation.replacement}"
            )
    return "\n".join(lines)


async def _run_calls(
    slugs: list[str], api_key: str, api_base: str, rows: list[dict[str, Any]]
) -> None:
    """Append one row per finished call, so an interrupted run keeps them."""
    for slug in slugs:
        for kind, extra in CALL_KINDS.items():
            summary = await probe_stream(
                model=f"baseten/{slug}",
                messages=_messages(),
                api_key=api_key,
                api_base=api_base,
                max_tokens=MAX_TOKENS,
                extra=extra,
            )
            rows.append(_row(slug, kind, summary))


def _table(rows: list[dict[str, Any]]) -> str:
    columns = (
        "model",
        "kind",
        "error",
        "first chunk ms",
        "first text ms",
        "finish",
        "in",
        "out",
        "reasoning",
        "cost USD",
    )
    out = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for r in rows:
        u = r["usage"] or {}

        def ms(value: float | None) -> str:
            return "-" if value is None else f"{value:.0f}"

        out.append(
            f"| {r['model']} | {r['kind']} | {r['error'] or ''} | {ms(r['first_chunk_ms'])} | "
            f"{ms(r['first_content_ms'])} | {r['finish_reason']} | {u.get('input_tokens')} | "
            f"{u.get('output_tokens')} | {u.get('reasoning_tokens')} | {r['estimated_cost_usd']} |"
        )
    return "\n".join(out)


def _write_results(
    results_dir: Path,
    started: datetime,
    api_base: str,
    rows: list[dict[str, Any]],
    *,
    interrupted: bool,
) -> Path:
    result = {
        "run_at": started.isoformat(timespec="seconds"),
        "litellm_version": version("litellm"),
        "api_base": api_base,
        "max_tokens": MAX_TOKENS,
        "interrupted": interrupted,
        "call_count": len(rows),
        "calls": rows,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    stem = f"baseten-smoke-{started:%Y%m%dT%H%M%S}"
    for n in range(1000):
        path = results_dir / (f"{stem}Z.json" if n == 0 else f"{stem}Z-{n}.json")
        try:
            with path.open("x", encoding="utf-8") as handle:  # never replace a run
                handle.write(json.dumps(result, indent=2) + "\n")
        except FileExistsError:
            continue
        return path
    raise RuntimeError("no free results file name")


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    ask: Callable[[str], str] = input,
    out: TextIO = sys.stdout,
    api_base: str = BASETEN_MODEL_API_BASE,  # test seam; not a command-line option
    results_dir: Path = RESULTS_DIR,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m spike.live_probe")
    parser.add_argument("--allow-paid", action="store_true", help="make real, billed calls")
    parser.add_argument(
        "--models",
        nargs="+",
        required=True,
        help="candidate slugs: " + ", ".join(c.slug for c in CANDIDATES),
    )
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ

    if len(set(args.models)) != len(args.models):
        print("A model is listed more than once. No calls made.", file=out)
        return 2
    unknown = [slug for slug in args.models if find(slug) is None]
    if unknown:
        print(f"Not a candidate: {', '.join(unknown)}", file=out)
        return 2
    plan = _plan_text(args.models)
    if not args.allow_paid:
        print(plan, file=out)
        print("Dry run. Add --allow-paid after the developer approved this run.", file=out)
        return 2
    api_key = env.get(KEY_VARIABLE, "")
    if not api_key.strip():
        print(f"{KEY_VARIABLE} is not set. No calls made.", file=out)
        return 2
    if ask(f"{plan}\nType 'yes' to make these billed calls: ").strip() != "yes":
        print("Cancelled. No calls made.", file=out)
        return 1

    started = datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    interrupted = True
    try:
        asyncio.run(_run_calls(args.models, api_key, api_base, rows))
        interrupted = False
    finally:
        # Written even on Ctrl-C: those calls were already paid for.
        path = _write_results(results_dir, started, api_base, rows, interrupted=interrupted)
    print(_table(rows), file=out)
    print(f"\nWrote {path.name} ({len(rows)} calls).", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
