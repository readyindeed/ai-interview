"""Keyless part of REA-36: model-map facts and local estimates, offline.

    uv run --locked python -m spike.keyless_report [--results-dir results]

For every target model (``spike.targets.ALL_TARGETS``) it records what LiteLLM's
local model map says (``max_input_tokens``, ``max_output_tokens``) and which
tokenizer ``litellm.token_counter`` uses. For the two default models it also
estimates every pack of the synthetic set through the app's own path
(``spike.estimates``). It writes ``results/keyless-<UTC time>.json`` (numbers
only) and prints the Markdown tables of the experiment document.

**Tokenizer and "fallback".** ``tokenizer`` is what ``select_tokenizer`` (the
choice ``token_counter`` makes) returns: a Hugging Face tokenizer bundled in the
LiteLLM wheel, or LiteLLM's default tiktoken encoding. Two flags, because they
differ for OpenAI:

* ``default_tiktoken_encoding``: LiteLLM counted with its default encoding.
  The experiment document calls this the tokenizer fallback (D9 wording,
  decided for REA-36 on 2026-12-04), OpenAI included.
* ``app_tokenizer_fallback``: what the app records in ``context_meta``. It is
  false for every ``openai`` model by design (``litellm_common``).

No network: the app's adapter module sets the offline environment and the
verified tiktoken cache before importing LiteLLM, and this module imports
LiteLLM only after it.
"""

import argparse
import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from app.llm.adapters import litellm_common  # noqa: F401  # offline env before litellm
from app.llm.contracts import ChatMessage
from litellm.utils import select_tokenizer

from spike.estimates import estimate, real_adapter
from spike.packs import load_pack_set
from spike.targets import ALL_TARGETS, DEFAULT_TARGETS, Target

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"


@dataclass(frozen=True)
class ModelFacts:
    provider: str
    model: str
    max_input_tokens: int | None
    max_output_tokens: int | None
    tokenizer: str
    default_tiktoken_encoding: bool
    app_tokenizer_fallback: bool


def _tokenizer_name(litellm_model: str) -> tuple[str, bool]:
    selected = select_tokenizer(litellm_model)
    # The union of tokenizer types has no common attribute; read the one each kind has.
    tokenizer: Any = selected["tokenizer"]
    if selected["type"] == "openai_tokenizer":
        return f"tiktoken:{tokenizer.name}", True
    return f"huggingface:vocab={tokenizer.get_vocab_size()}", False


def model_facts(target: Target) -> ModelFacts:
    adapter = real_adapter(target)
    window = adapter.model_window(target.model)
    # Both adapters send ``<provider>/<model>`` to LiteLLM.
    tokenizer, default_encoding = _tokenizer_name(f"{target.provider}/{target.model}")
    probe = adapter.count_tokens(target.model, [ChatMessage(role="user", content="probe")])
    return ModelFacts(
        provider=target.provider,
        model=target.model,
        max_input_tokens=window.max_input_tokens,
        max_output_tokens=window.max_output_tokens,
        tokenizer=tokenizer,
        default_tiktoken_encoding=default_encoding,
        app_tokenizer_fallback=probe.tokenizer_fallback,
    )


async def _estimates() -> list[dict[str, Any]]:
    rows = []
    for target in DEFAULT_TARGETS:
        for spec in load_pack_set():
            result = await estimate(target, spec)
            rows.append(
                {
                    "provider": target.provider,
                    "model": target.model,
                    "pack": spec.id,
                    "task": spec.task,
                    "messages": spec.messages,
                    "estimated_input_tokens": result.estimated_input_tokens,
                    "input_budget": result.input_budget,
                    "app_tokenizer_fallback": result.tokenizer_fallback,
                }
            )
    return rows


def build_report() -> dict[str, Any]:
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "litellm_version": metadata.version("litellm"),
        "models": [asdict(model_facts(target)) for target in ALL_TARGETS],
        "estimates": asyncio.run(_estimates()),
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "| Provider | Model | max_input_tokens | max_output_tokens | Tokenizer "
        "| Default tiktoken encoding | App `tokenizer_fallback` |",
        "|---|---|---|---|---|---|---|",
    ]
    for m in report["models"]:
        lines.append(
            f"| {m['provider']} | `{m['model']}` | {m['max_input_tokens']} "
            f"| {m['max_output_tokens']} | {m['tokenizer']} "
            f"| {m['default_tiktoken_encoding']} | {m['app_tokenizer_fallback']} |"
        )
    lines += ["", "| Model | Pack | Messages | Estimated input tokens | Input budget |"]
    lines.append("|---|---|---|---|---|")
    for e in report["estimates"]:
        lines.append(
            f"| `{e['model']}` | {e['pack']} | {e['messages']} "
            f"| {e['estimated_input_tokens']} | {e['input_budget']} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> Path:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)
    results_dir: Path = args.results_dir
    report = build_report()
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = results_dir / f"keyless-{stamp}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(markdown(report))
    print(f"\nwritten: {path}")
    return path


if __name__ == "__main__":
    main()
