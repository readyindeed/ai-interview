"""Print the LiteLLM local-map facts for every candidate as a Markdown table.

    uv run --locked python -m spike.keyless_report

Keyless and offline. The findings document quotes this output.
"""

from importlib.metadata import version

from spike.offline_env import apply_offline_env

apply_offline_env()  # before litellm is imported below

from spike.candidates import CANDIDATES  # noqa: E402
from spike.model_map import inspect_model  # noqa: E402

_COLUMNS = (
    "slug",
    "Baseten deprecation",
    "max input",
    "max output",
    "$/1M in",
    "$/1M cached in",
    "$/1M out",
    "function calling",
    "response schema",
    "reasoning",
    "parallel fc flag",
)


def _cell(value: object) -> str:
    if value is None:
        return "absent"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def render() -> str:
    lines = [
        f"LiteLLM local model map, litellm {version('litellm')} (offline, bundled JSON)",
        "",
        "| " + " | ".join(_COLUMNS) + " |",
        "|" + "---|" * len(_COLUMNS),
    ]
    for candidate in CANDIDATES:
        facts = inspect_model(candidate.litellm_model)
        deprecation = (
            "-"
            if candidate.deprecation is None
            else f"{candidate.deprecation.inactive_after} → `{candidate.deprecation.replacement}`"
        )
        cells = [
            f"`{candidate.slug}`",
            deprecation,
            *(
                _cell(v)
                for v in (
                    facts.max_input_tokens,
                    facts.max_output_tokens,
                    facts.input_usd_per_mtok,
                    facts.cached_input_usd_per_mtok,
                    facts.output_usd_per_mtok,
                    facts.supports_function_calling,
                    facts.supports_response_schema,
                    facts.supports_reasoning,
                    facts.supports_parallel_function_calling,
                )
            ),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    print(render())
