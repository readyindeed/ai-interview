"""Paid smoke: tools and the structured decision in one call. Runs only when approved.

    uv run --locked python -m spike.live_smoke                                  # dry run
    uv run --locked python -m spike.live_smoke --allow-paid [--providers openai baseten]

Without ``--allow-paid`` it prints the plan and LiteLLM's local capability facts
and sends nothing. A paid run needs, per provider, explicit developer approval
for that run (AGENTS.md §2), ``--allow-paid``, the key in ``APP_OPENAI_API_KEY``
/ ``APP_BASETEN_API_KEY`` and an interactive ``yes``.

Five probes per provider, synthetic prompts only (``spike.prompts``):

1. ``tool_auto``: tools + schema, ``tool_choice="auto"``, a prompt asking for two
   estimates. Does a tool call come back, and does ``parallel_tool_calls=false``
   hold it to one call?
2. ``tool_forced``: the same, with ``tool_choice`` naming the function. Evidence
   of tool calling if the model answers ``auto`` in text (as in REA-39).
3. ``decision_with_tools``: tools + schema, a prompt that needs no tool. A valid
   decision?
4. ``decision_without_tools``: probe 3 without the tool arguments. The input
   usage difference to probe 3 is what the tool definitions cost.
5. ``finalization`` (D13): no tools, schema, after the first real tool call of
   probe 1 (else probe 2, else a synthetic one) and a synthetic D5 result. A
   valid decision?

Each probe runs once; a failure is recorded and the next probe runs. LiteLLM and
SDK retries are off. The results file (``results/``, gitignored) holds numbers,
codes, enums and model names only: never prompt or answer text, tool arguments,
provider error text or the key.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from typing import Any, TextIO

from app.llm.adapters.litellm_common import model_pricing
from app.llm.usage import estimate_cost

from spike.calls import (
    DECISION_MAX_OUTPUT_TOKENS,
    DECISION_REASONING_EFFORT,
    Step,
    decision_call_kwargs,
    finalization_messages,
    run_call,
    summarize,
)
from spike.capabilities import capability_report
from spike.prompts import NO_TOOL_NEEDED, TWO_ESTIMATES
from spike.targets import TARGETS, Target

RESULTS_DIR = Path(__file__).resolve().parents[1] / "results"
FORCED = {"type": "function", "function": {"name": "estimate_capacity"}}
SYNTHETIC_CALL = {
    "id": "call_spike_synthetic",
    "name": "estimate_capacity",
    "arguments_raw": json.dumps(
        {
            "daily_active_users": 50_000_000,
            "reads_per_user_per_day": 20,
            "writes_per_user_per_day": 2,
            "avg_read_response_bytes": 2000,
            "avg_write_payload_bytes": 500,
            "retention_days": 1825,
            "replication_factor": 3,
            "peak_to_average_ratio": None,
        },
        separators=(",", ":"),
    ),
}


@dataclass(frozen=True)
class Probe:
    name: str
    tools: bool
    tool_choice: str | dict[str, Any] = "auto"


PROBES = (
    Probe("tool_auto", tools=True),
    Probe("tool_forced", tools=True, tool_choice=FORCED),
    Probe("decision_with_tools", tools=True),
    Probe("decision_without_tools", tools=False),
    Probe("finalization", tools=False),
)


@dataclass(frozen=True)
class ProbeResult:
    probe: str
    provider: str
    model_requested: str
    model_reported: str | None
    tools_sent: bool
    tool_choice: str | None  # None when no tools were sent
    parallel_tool_calls_sent: bool | None
    reasoning_effort: str
    finalization_source: str | None
    latency_ms: int
    error: dict[str, Any] | None
    kind: str | None
    finish_reason: str | None
    tool_calls: list[dict[str, Any]]
    content_chars: int | None
    content_discarded: bool | None
    decision_valid: bool | None
    decision_intent: str | None
    decision_action: str | None
    reasoning_chars: int | None
    usage: dict[str, Any] | None
    usage_source: str
    estimated_cost_usd: str | None


def _messages(probe: Probe, steps: Mapping[str, Step]) -> tuple[list[dict[str, Any]], str | None]:
    if probe.name in ("tool_auto", "tool_forced"):
        return TWO_ESTIMATES, None
    if probe.name in ("decision_with_tools", "decision_without_tools"):
        return NO_TOOL_NEEDED, None
    for source in ("tool_auto", "tool_forced"):
        step = steps.get(source)
        if step is not None and step.tool_calls:
            call = step.tool_calls[0]
            if call.id and call.name and call.arguments_raw is not None:
                real = {"id": call.id, "name": call.name, "arguments_raw": call.arguments_raw}
                return finalization_messages(TWO_ESTIMATES, real), source
    return finalization_messages(TWO_ESTIMATES, SYNTHETIC_CALL), "synthetic"


def _error(exc: Exception) -> dict[str, Any]:
    """Class and status code only: the provider's text can echo request content."""
    status = getattr(exc, "status_code", None)
    return {"class": type(exc).__name__, "status": status if isinstance(status, int) else None}


def _result(
    target: Target,
    probe: Probe,
    source: str | None,
    latency_ms: int,
    step: Step | None,
    error: dict[str, Any] | None,
) -> ProbeResult:
    effort = DECISION_REASONING_EFFORT[target.provider]
    usage = step.usage if step is not None else None
    cost = estimate_cost(usage, model_pricing(target.litellm_model))
    return ProbeResult(
        probe=probe.name,
        provider=target.provider,
        model_requested=target.model,
        model_reported=step.model_reported if step else None,
        tools_sent=probe.tools,
        tool_choice=(
            None
            if not probe.tools
            else probe.tool_choice
            if isinstance(probe.tool_choice, str)
            else "forced"
        ),
        parallel_tool_calls_sent=False if probe.tools else None,
        reasoning_effort=effort or "provider_default",
        finalization_source=source,
        latency_ms=latency_ms,
        error=error,
        kind=step.kind if step else None,
        finish_reason=step.finish_reason if step else None,
        tool_calls=[
            {
                "name": call.name,
                "id_present": bool(call.id),
                "arguments_type": call.arguments_type,
                "arguments_json_ok": call.arguments_json_ok,
                "arguments_valid": call.arguments_valid,
            }
            for call in (step.tool_calls if step else ())
        ],
        content_chars=step.content_chars if step else None,
        content_discarded=step.content_discarded if step else None,
        decision_valid=step.decision_valid if step else None,
        decision_intent=step.decision_intent if step else None,
        decision_action=step.decision_action if step else None,
        reasoning_chars=step.reasoning_chars if step else None,
        usage=usage.model_dump() if usage is not None else None,
        usage_source="provider" if usage is not None else "unknown",
        estimated_cost_usd=str(cost) if cost is not None else None,
    )


async def run_target(
    target: Target, key: str, *, api_base: str | None = None, pace_seconds: float = 1.0
) -> list[ProbeResult]:
    """The five probes against one provider, in order. ``api_base`` is for tests only."""
    base = api_base or target.api_base
    steps: dict[str, Step] = {}
    results = []
    for index, probe in enumerate(PROBES):
        if index and pace_seconds:
            await asyncio.sleep(pace_seconds)
        messages, source = _messages(probe, steps)
        kwargs = decision_call_kwargs(
            target,
            messages,
            api_key=key,
            api_base=base,
            tools=probe.tools,
            tool_choice=probe.tool_choice,
        )
        started = time.perf_counter()
        step: Step | None = None
        error = None
        try:
            step = summarize(await run_call(kwargs))
            steps[probe.name] = step
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = _error(exc)
        latency_ms = round((time.perf_counter() - started) * 1000)
        results.append(_result(target, probe, source, latency_ms, step, error))
    return results


def _capabilities(target: Target) -> dict[str, Any]:
    return {name: asdict(cap) for name, cap in capability_report(target).items()}


def write_results(runs: Mapping[str, Sequence[ProbeResult]], results_dir: Path) -> Path:
    now = datetime.now(UTC)
    data = {
        "task": "REA-40",
        "run_at": now.isoformat(timespec="seconds"),
        "litellm_version": metadata.version("litellm"),
        "max_tokens": DECISION_MAX_OUTPUT_TOKENS,
        "capabilities": {p: _capabilities(TARGETS[p]) for p in runs if p in TARGETS},
        "runs": {p: [asdict(r) for r in results] for p, results in runs.items()},
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"tools-smoke-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def _plan_line(target: Target) -> str:
    pricing = model_pricing(target.litellm_model)
    ceiling = (
        f"output ceiling ${pricing.output_per_token * DECISION_MAX_OUTPUT_TOKENS * len(PROBES):.4f}"
        if pricing
        else "unpriced"
    )
    effort = DECISION_REASONING_EFFORT[target.provider] or "provider default"
    return (
        f"  {target.provider}: {target.model}, {len(PROBES)} calls, "
        f"max_tokens={DECISION_MAX_OUTPUT_TOKENS}, reasoning_effort={effort}, {ceiling} "
        f"(plus input at ${pricing.input_per_token if pricing else Decimal(0)}/token)"
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--providers", nargs="+", choices=sorted(TARGETS), default=sorted(TARGETS))
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument("--pace-seconds", type=float, default=1.0)
    args = parser.parse_args(argv)
    env = dict(environ) if environ is not None else dict(os.environ)
    targets = [TARGETS[p] for p in args.providers]

    print(
        f"Plan: {len(PROBES)} probes per provider ({', '.join(p.name for p in PROBES)})",
        file=stdout,
    )
    for target in targets:
        print(_plan_line(target), file=stdout)
        for name, cap in capability_report(target).items():
            print(
                f"    {name}: map={cap.map_value} helper={cap.helper} -> {cap.status}", file=stdout
            )
    total = len(targets) * len(PROBES)
    if not args.allow_paid:
        print(f"dry run: {total} calls planned, nothing was sent.", file=stdout)
        return 0

    keys = {}
    for target in targets:
        key = env.get(target.key_variable, "").strip()
        if not key:
            print(f"{target.key_variable} is not set: nothing was sent.", file=stdout)
            return 2
        keys[target.provider] = key

    print(f"Type yes to send {total} paid calls: ", end="", file=stdout)
    stdout.flush()
    if stdin.readline().strip() != "yes":
        print("not confirmed: nothing was sent.", file=stdout)
        return 1

    async def run() -> dict[str, list[ProbeResult]]:
        return {
            t.provider: await run_target(t, keys[t.provider], pace_seconds=args.pace_seconds)
            for t in targets
        }

    runs = asyncio.run(run())
    path = write_results(runs, args.results_dir)
    for provider, results in runs.items():
        for r in results:
            print(
                f"  {provider} {r.probe}: kind={r.kind} finish={r.finish_reason} "
                f"calls={len(r.tool_calls)} valid={r.decision_valid} error={r.error} "
                f"usage={r.usage} cost={r.estimated_cost_usd}",
                file=stdout,
            )
    print(f"results: {path}", file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
