"""Keyed part of REA-36: actual input tokens against the local estimate. PAID.

    uv run --locked python -m spike.live_calibration                      # dry run: plan only
    uv run --locked python -m spike.live_calibration --allow-paid [--providers openai baseten]

Every run needs explicit developer approval for that run (AGENTS.md §2, §7),
naming the provider, model and case count. A paid run also needs
``--allow-paid``, the provider key in ``APP_OPENAI_API_KEY`` /
``APP_BASETEN_API_KEY`` and an interactive ``yes``. The dry run shows the plan
and a cost ceiling and sends nothing.

**What one pack does.** The pack is estimated exactly as the app does
(``spike.estimates``), then sent through the app's ``LlmGateway`` with the
session-provider rules: one provider, the task's profile and model, the task's
real call shape. Decision and summary are structured calls with their real
schemas (``InterviewDecision``, ``PhaseSummaryOutput``); the response is a
stream. Only ``max_output_tokens`` differs: 1, to keep cost minimal. The answer
is cut off at once, so the gateway ends the call with ``decision_truncated`` or
``response_truncated``; both are permanent, so the gateway does not retry them.
A transient error is retried by the gateway's own policy, and every attempt is
recorded and counted.

**GPT-5 and a limit of 1 (found in the first approved run, 2026-12-04).**
OpenAI rejects ``max_completion_tokens=1`` for GPT-5.x with a 400 ("could not
finish the message because max_tokens ... was reached"). LiteLLM 1.111.0
(``llms/openai/common_utils.py``) turns that 400 into a made-up completion: its
own local prompt count as ``prompt_tokens`` and ``completion_tokens=0``, and a
stream chunk without usage. So ``--output-limits app`` sends the app's own
limits instead (``app.context.limits.TASK_MAX_OUTPUT_TOKENS``), and usage with
``output_tokens == 0`` is never taken as a measurement: a provider that
answered reports at least one output token. It is recorded as unknown with
``usage_note = "litellm_synthetic"``.

**What is recorded.** The gateway's attempt records (``AttemptRecord``): usage
as the provider reported it, ``None`` when it reported none (never zero), and
the estimated cost from LiteLLM's local price map. The actual input tokens of a
pack are those of its last attempt that reported usage. The results file
(``results/live-<UTC time>.json``, gitignored) holds numbers, codes and model
names only: never prompt or answer text, never the key.

**What a structured call adds.** The local estimate counts the rendered
messages only, as the budget does. A structured call also sends its JSON schema,
which the provider counts as input. So for decision and summary the ratio
includes the schema overhead the budget does not see.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
from collections.abc import Mapping, Sequence
from contextlib import aclosing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from typing import Any, Literal, TextIO

from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.context.summaries import PhaseSummaryOutput
from app.interview.domain.decision import InterviewDecision
from app.interview.workflow.prompts import prompt_ref_for, summary_prompt_ref
from app.llm.contracts import AttemptRecord, PromptRef
from app.llm.errors import LlmError
from app.llm.gateway import DEFAULT_RETRY_POLICY
from app.llm.ports import LlmAdapter

from spike.estimates import estimate, gateway_for, real_adapter
from spike.packs import PackSpec, Task, load_pack_set
from spike.stats import (
    error_ratio,
    near_budget,
    recommended_margin_percent,
    required_margin,
    summarize,
)
from spike.targets import DEFAULT_TARGETS, Target

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"
type OutputLimits = Literal["one", "app"]
KEY_VARIABLES: Mapping[str, str] = {
    "openai": "APP_OPENAI_API_KEY",
    "baseten": "APP_BASETEN_API_KEY",
}
# The gateway's default retry policy: the spike does not change it.
MAX_ATTEMPTS = DEFAULT_RETRY_POLICY.max_retries + 1


def paid_adapter(target: Target, key: str) -> LlmAdapter:
    """The adapter that can call the provider. Built only after every gate passed."""
    return real_adapter(target, key)


def output_limit(task: Task, limits: OutputLimits) -> int:
    if limits == "one":
        return 1
    return TASK_MAX_OUTPUT_TOKENS[task]


@dataclass(frozen=True)
class PackResult:
    pack: str
    task: str
    max_output_tokens: int
    estimated_input_tokens: int
    input_budget: int
    actual_input_tokens: int | None
    # ``provider`` (usage as reported), ``not_reported`` or ``litellm_synthetic``.
    usage_note: str
    cached_input_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None
    error_ratio: float | None
    attempts: int
    attempt_statuses: list[str]
    error_code: str | None
    model_reported: str | None
    # Sum over attempts; ``None`` when any attempt's cost is unknown.
    estimated_cost_usd: str | None


def _prompt_ref(spec: PackSpec) -> PromptRef:
    if spec.task == "summary":
        return summary_prompt_ref()
    return prompt_ref_for(spec.task, spec.phase)


def _cost(records: Sequence[AttemptRecord]) -> str | None:
    total = Decimal(0)
    for record in records:
        if record.estimated_cost_usd is None:
            return None
        total += record.estimated_cost_usd
    return str(total)


async def measure(
    target: Target,
    adapter: LlmAdapter,
    specs: Sequence[PackSpec],
    *,
    output_limits: OutputLimits = "one",
) -> list[PackResult]:
    records: list[AttemptRecord] = []

    async def recorder(record: AttemptRecord) -> None:
        records.append(record)

    gateway = gateway_for(target, adapter, recorder)
    results = []
    for spec in specs:
        first = len(records)
        local = await estimate(target, spec, gateway)
        request = gateway.build_request(
            task=spec.task,
            messages=local.messages,
            prompt_ref=_prompt_ref(spec),
            max_output_tokens=output_limit(spec.task, output_limits),
            context_meta=local.context_meta,
        )
        error_code = None
        try:
            if spec.task == "decision":
                await gateway.invoke_structured(request, InterviewDecision)
            elif spec.task == "summary":
                await gateway.invoke_structured(request, PhaseSummaryOutput)
            else:
                async with aclosing(gateway.stream(request)) as stream:
                    async for _ in stream:
                        pass
        except LlmError as error:
            error_code = error.code
        attempts = records[first:]
        reported = [r for r in attempts if r.usage is not None]
        usage = reported[-1].usage if reported else None
        note = "not_reported" if usage is None else "provider"
        if usage is not None and usage.output_tokens == 0:
            usage, note = None, "litellm_synthetic"
        actual = usage.input_tokens if usage is not None else None
        results.append(
            PackResult(
                pack=spec.id,
                task=spec.task,
                max_output_tokens=request.max_output_tokens,
                estimated_input_tokens=local.estimated_input_tokens,
                input_budget=local.input_budget,
                actual_input_tokens=actual,
                usage_note=note,
                cached_input_tokens=usage.cached_input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                reasoning_tokens=usage.reasoning_tokens if usage else None,
                error_ratio=error_ratio(estimated=local.estimated_input_tokens, actual=actual),
                attempts=len(attempts),
                attempt_statuses=[r.status for r in attempts],
                error_code=error_code,
                model_reported=reported[-1].model_reported if usage else None,
                estimated_cost_usd=_cost(attempts),
            )
        )
    return results


def _summary(results: Sequence[PackResult]) -> dict[str, Any]:
    by_task: dict[str, Any] = {}
    for task in ("decision", "response", "summary"):
        ratios = [r.error_ratio for r in results if r.task == task]
        by_task[task] = asdict(summarize(ratios))
    ratios = [r.error_ratio for r in results]
    near = near_budget((r.estimated_input_tokens, r.input_budget, r.error_ratio) for r in results)
    # actual - estimated: the fixed part the estimate misses (the schema of a
    # structured call); per task, median over the packs with known usage.
    residuals: dict[str, float | None] = {}
    for task in ("decision", "response", "summary"):
        known = [
            r.actual_input_tokens - r.estimated_input_tokens
            for r in results
            if r.task == task and r.actual_input_tokens is not None
        ]
        residuals[task] = statistics.median(known) if known else None
    return {
        "all": asdict(summarize(ratios)),
        "by_task": by_task,
        "near_budget": asdict(summarize(near)),
        "required_margin_near_budget": required_margin(near),
        "recommended_margin_percent": recommended_margin_percent(near),
        "median_residual_tokens": residuals,
        "retries": sum(r.attempts - 1 for r in results),
    }


def write_results(
    results_dir: Path,
    runs: Mapping[Target, Sequence[PackResult]],
    output_limits: OutputLimits = "one",
) -> Path:
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "litellm_version": metadata.version("litellm"),
        "output_limits": output_limits,
        "runs": [
            {
                "provider": target.provider,
                "model": target.model,
                "packs": [asdict(r) for r in results],
                "summary": _summary(results),
            }
            for target, results in runs.items()
        ],
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = results_dir / f"live-{stamp}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def _limits_text(limits: OutputLimits) -> str:
    if limits == "one":
        return "1"
    tasks: tuple[Task, ...] = ("decision", "response", "summary")
    return ", ".join(f"{t} {output_limit(t, limits)}" for t in tasks)


async def _plan_line(target: Target, specs: Sequence[PackSpec], limits: OutputLimits) -> str:
    tokens = sum([(await estimate(target, spec)).estimated_input_tokens for spec in specs])
    output = sum(output_limit(spec.task, limits) for spec in specs)
    pricing = real_adapter(target).pricing(target.model)
    if pricing is None:
        cost = "unknown (unpriced in the local map)"
    else:
        # A ceiling: every call is assumed to use its whole output limit.
        once = tokens * pricing.input_per_token + output * pricing.output_per_token
        cost = f"at most ${once:.4f}, ${once * MAX_ATTEMPTS:.4f} with every retry"
    return (
        f"  {target.provider} {target.model}: {len(specs)} calls, "
        f"about {tokens} estimated input tokens, "
        f"max_output_tokens={_limits_text(limits)}, cost {cost}"
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--providers", nargs="+", choices=sorted(KEY_VARIABLES), default=sorted(KEY_VARIABLES)
    )
    parser.add_argument("--allow-paid", action="store_true")
    # "one": the issue's limit of 1. "app": the app's own limits, for GPT-5 (see above).
    parser.add_argument("--output-limits", choices=["one", "app"], default="one")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument("--pace-seconds", type=float, default=2.0)
    args = parser.parse_args(argv)
    env = dict(environ) if environ is not None else dict(os.environ)
    targets = [t for t in DEFAULT_TARGETS if t.provider in args.providers]
    specs = load_pack_set()
    limits: OutputLimits = args.output_limits

    async def plan() -> list[str]:
        return [await _plan_line(target, specs, limits) for target in targets]

    print("Plan (one call per pack, through the app's gateway):", file=stdout)
    for line in asyncio.run(plan()):
        print(line, file=stdout)
    if not args.allow_paid:
        print("dry run: nothing was sent. A paid run needs approval and --allow-paid.", file=stdout)
        return 0

    keys = {}
    for target in targets:
        key = env.get(KEY_VARIABLES[target.provider], "").strip()
        if not key:
            print(f"{KEY_VARIABLES[target.provider]} is not set: nothing was sent.", file=stdout)
            return 2
        keys[target] = key

    total = len(targets) * len(specs)
    print(f"Type yes to send {total} paid calls: ", end="", file=stdout)
    stdout.flush()
    if stdin.readline().strip() != "yes":
        print("not confirmed: nothing was sent.", file=stdout)
        return 1

    async def run() -> dict[Target, list[PackResult]]:
        runs = {}
        for target in targets:
            results = []
            for spec in specs:
                adapter = paid_adapter(target, keys[target])
                results += await measure(target, adapter, [spec], output_limits=limits)
                await asyncio.sleep(args.pace_seconds)
            runs[target] = results
        return runs

    runs = asyncio.run(run())
    path = write_results(args.results_dir, runs, limits)
    for target, results in runs.items():
        summary = _summary(results)
        print(f"{target.provider} {target.model}: {json.dumps(summary)}", file=stdout)
    print(f"written: {path}", file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
