"""``python -m evals compare <result_a.json> <result_b.json>`` (REA-97, M07 D10, A8).

Reads two run results of the same kind and prints what changed between them. It
writes nothing, makes no provider call, opens no database and needs no key.

**What it prints**

* **Configuration differences**: every value of ``mode``, ``adapter``, ``split``,
  ``experiment`` and ``versions`` that differs (provider, models, prompt,
  workflow, dataset path and SHA-256, scenario versions, pacing, the effective
  reasoning setting per task, ...), and the judge id. A value one file lacks is
  ``unknown``: older files lack newer fields (REA-121), and identical
  ``reasoning_effort: runtime`` selectors can hide different wire settings.
* **Per arm** (an M01 workflow result has one group, ``summary``): the case
  counts, then every numeric metric as ``a -> b (delta)``. ``null`` is unknown on
  either side and its delta is unknown, never 0.
* **Retries per arm** (REA-119): attempts, retry attempts, retried calls and
  rate-limited attempts, so a latency or call-count delta is never read without
  its retry noise. A file written before the counters existed shows unknown.
* **The judge apart** (REA-117): judge calls, usage and retries are never merged
  into an arm's.

**What it refuses** (exit 2): two different kinds (or report suites), and files
that are not run results: a re-judge, a relabel or a calibration describes
another run, so comparing them as runs would mislead.

Fake results check wiring, not model quality; the output says so when either
file is fake.
"""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

RUN_KINDS = (
    "workflow",
    "comparison",
    "context_retention",
    "canvas_grounding",
    "tools",
    "report",
    "session",
)
CONFIG_KEYS = ("mode", "adapter", "split", "heldout_confirmed", "experiment", "versions", "aborted")
RETRY_FIELDS = ("llm_calls", "retry_attempts", "retried_calls", "rate_limited_attempts")
UNKNOWN = "unknown"
FAKE_NOTE = (
    "a fake result checks the wiring, not model quality: its deltas say nothing about a model"
)


class CompareError(Exception):
    """The two files cannot be compared. The message says why."""


def load_result(path: Path) -> dict[str, Any]:
    """A run result, with ``kind`` filled in (``workflow`` for an M01 file)."""
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise CompareError(f"{path.name} is not a JSON result file") from None
    except OSError as exc:
        raise CompareError(f"{path.name}: {exc.strerror}") from None
    if not isinstance(data, dict):
        raise CompareError(f"{path.name} is not a result file")
    kind = data.get("kind") or "workflow"
    if kind not in RUN_KINDS:
        raise CompareError(f"{path.name} ({kind}) is not a run result; compare two runs")
    return {**data, "kind": kind, "_file": path.name}


def _flatten(value: Any, prefix: str, into: dict[str, Any]) -> None:
    """Dotted keys of every leaf; a list is one leaf (as JSON)."""
    if isinstance(value, Mapping):
        for key, inner in value.items():
            _flatten(inner, f"{prefix}.{key}" if prefix else str(key), into)
    elif isinstance(value, list):
        into[prefix] = json.dumps(value, sort_keys=True)
    else:
        into[prefix] = value


def _config(result: Mapping[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key in CONFIG_KEYS:
        if key in result:
            _flatten(result[key], key, found)
    found.pop("experiment.description", None)
    judge = result.get("judge")
    if isinstance(judge, Mapping) and judge.get("judge") is not None:
        found["judge"] = judge["judge"]
    return found


def _config_differences(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[dict[str, Any]]:
    first, second = _config(a), _config(b)
    keys = list(first) + [k for k in second if k not in first]
    return [
        {"key": key, "a": first.get(key, UNKNOWN), "b": second.get(key, UNKNOWN)}
        for key in keys
        if first.get(key, UNKNOWN) != second.get(key, UNKNOWN)
    ]


def _numbers(group: Mapping[str, Any]) -> dict[str, float | int | None]:
    """Every numeric leaf of a metrics group (``None`` is an unknown number)."""
    flat: dict[str, Any] = {}
    _flatten(group, "", flat)
    return {
        key: value
        for key, value in flat.items()
        if key != "cases"
        and (value is None or (isinstance(value, int | float) and not isinstance(value, bool)))
    }


def _delta(a: Any, b: Any) -> float | int | None:
    if not isinstance(a, int | float) or not isinstance(b, int | float):
        return None
    difference = b - a
    return difference if isinstance(difference, int) else round(difference, 6)


def _pair(a: Any, b: Any) -> dict[str, Any]:
    return {"a": a, "b": b, "delta": _delta(a, b)}


def _retries(group: Mapping[str, Any] | None) -> dict[str, Any]:
    usage = group.get("usage") if group is not None else None
    source = usage if isinstance(usage, Mapping) else group or {}
    return {name: source.get(name) for name in RETRY_FIELDS}


def _retry_pairs(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> dict[str, Any]:
    first, second = _retries(a), _retries(b)
    return {name: _pair(first[name], second[name]) for name in RETRY_FIELDS}


def _groups(result: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    if result["kind"] == "workflow":
        summary = result.get("summary")
        return {"summary": summary} if isinstance(summary, Mapping) else {}
    arms = result.get("arms")
    return (
        {k: v for k, v in arms.items() if isinstance(v, Mapping)}
        if isinstance(arms, Mapping)
        else {}
    )


def compare(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    """What changed from run ``a`` to run ``b`` (see the module docstring)."""
    if a["kind"] != b["kind"]:
        raise CompareError(f"results of different kinds: {a['kind']} vs {b['kind']}")
    if a.get("suite") != b.get("suite"):
        raise CompareError(f"results of different suites: {a.get('suite')} vs {b.get('suite')}")
    first, second = _groups(a), _groups(b)
    arms: dict[str, Any] = {}
    for name in [k for k in first if k in second]:
        own, theirs = _numbers(first[name]), _numbers(second[name])
        keys = list(own) + [k for k in theirs if k not in own]
        arms[name] = {
            "cases": {"a": first[name].get("cases"), "b": second[name].get("cases")},
            "retries": _retry_pairs(first[name], second[name]),
            "metrics": [{"metric": k, **_pair(own.get(k), theirs.get(k))} for k in keys],
        }
    judges = [r.get("judge") for r in (a, b)]
    judge = None
    if any(isinstance(j, Mapping) for j in judges):
        usages = [j.get("usage") if isinstance(j, Mapping) else None for j in judges]
        judge = {
            "retries": _retry_pairs(
                usages[0] if isinstance(usages[0], Mapping) else None,
                usages[1] if isinstance(usages[1], Mapping) else None,
            )
        }
    return {
        "kind": a["kind"],
        "suite": a.get("suite"),
        "a": {"run_id": a.get("run_id"), "file": a.get("_file"), "mode": a.get("mode")},
        "b": {"run_id": b.get("run_id"), "file": b.get("_file"), "mode": b.get("mode")},
        "config_differences": _config_differences(a, b),
        "only_in_a": [k for k in first if k not in second],
        "only_in_b": [k for k in second if k not in first],
        "arms": arms,
        "judge": judge,
        "note": FAKE_NOTE if "fake" in (a.get("mode"), b.get("mode")) else None,
    }


def _text(value: Any) -> str:
    return UNKNOWN if value is None else str(value)


def _row(name: str, pair: Mapping[str, Any]) -> str:
    delta = pair["delta"]
    if delta is None:
        change = "delta unknown" if pair["a"] != pair["b"] else "no change"
    elif delta == 0:
        change = "no change"
    else:
        change = f"{delta:+}"
    return f"{name}: {_text(pair['a'])} -> {_text(pair['b'])} ({change})"


def print_comparison(found: Mapping[str, Any], stdout: TextIO) -> None:
    a, b = found["a"], found["b"]
    suite = f", suite {found['suite']}" if found["suite"] else ""
    stdout.write(
        f"compare: {a['run_id']} ({a['file']}) -> {b['run_id']} ({b['file']}), "
        f"kind {found['kind']}{suite}\n"
    )
    stdout.write("configuration differences:\n")
    for difference in found["config_differences"]:
        stdout.write(
            f"  {difference['key']}: {_text(difference['a'])} -> {_text(difference['b'])}\n"
        )
    if not found["config_differences"]:
        stdout.write("  (none)\n")
    for side in ("a", "b"):
        if found[f"only_in_{side}"]:
            stdout.write(f"only in {side}: {', '.join(found[f'only_in_{side}'])}\n")
    for name, arm in found["arms"].items():
        cases = arm["cases"]
        stdout.write(f"[{name}] cases: {_text(cases['a'])} -> {_text(cases['b'])}\n")
        stdout.write("  retries:\n")
        for field, pair in arm["retries"].items():
            stdout.write(f"    {_row(field, pair)}\n")
        stdout.write("  metrics:\n")
        for row in arm["metrics"]:
            stdout.write(f"    {_row(row['metric'], row)}\n")
    if found["judge"] is not None:
        stdout.write("[judge, apart from the arms] retries:\n")
        for field, pair in found["judge"]["retries"].items():
            stdout.write(f"    {_row(field, pair)}\n")
    if found["note"]:
        stdout.write(f"note: {found['note']}\n")
