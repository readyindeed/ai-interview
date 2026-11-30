# Baseten Model API eligibility spike (M01-T09, REA-39)

A throwaway, isolated uv project. The app never imports it (M00 D1). Findings and the recommended
`APP_BASETEN_MODEL` default are in
[`docs/development/experiments/M01-baseten-eligibility.md`](../../docs/development/experiments/M01-baseten-eligibility.md).

It pins litellm 1.111.0, the M01 D2 candidate (T02 has not merged an app pin yet). The lock resolves
the same versions as `spikes/llm-compat`, except httpx (0.28.1 here, because this project does not
pull in the app's dev group).

## Keyless checks (no key, no network)

From this folder:

```sh
uv sync --locked                                   # downloads packages; not runtime traffic
uv run --locked pytest -v                          # LiteLLM behavior against a loopback fake
uv run --locked python -m spike.keyless_report     # LiteLLM local-map facts per candidate
```

- `tests/conftest.py` sets the M00 D10 offline variables, removes `BASETEN_API_KEY` /
  `BASETEN_API_BASE`, and installs the outbound guard and the recording proxy (copied from
  `spikes/llm-compat`). A test fails if anything tries to leave loopback.
- `spike/fake_baseten.py` is a loopback OpenAI-compatible streaming server. It proves what LiteLLM
  sends for `baseten/<model>` and how it maps the chunks back. It does not prove anything about
  Baseten itself.

## Paid smoke (needs explicit approval for each run)

```sh
uv run --locked python -m spike.live_probe --models <slug> ...               # dry run: plan only
APP_BASETEN_API_KEY=... uv run --locked python -m spike.live_probe --allow-paid --models <slug> ...
```

- It needs `--allow-paid`, `APP_BASETEN_API_KEY` (never `BASETEN_API_KEY`) and an interactive `yes`.
  Before you type `yes`, it shows the models and the number of calls.
- It makes 5 short calls per model, all with `max_tokens=1024` and a neutral prompt:
  - default reasoning
  - `reasoning_effort="none"`
  - `response_format` JSON schema
  - a forced tool call with `parallel_tool_calls=false`
  - a strict schema shaped like the M02 decision, with `maxLength` and `maxItems` (REA-16)
- The results go to `results/` (gitignored). The file holds timings, usage, finish reasons and cost
  estimates only. It never holds answer text, provider error text or the key.
- Do not paste a key into a command that gets logged. Prefer reading it from a file you control,
  for example `APP_BASETEN_API_KEY="$(tr -d '[:space:]' < /path/to/key)"`.
