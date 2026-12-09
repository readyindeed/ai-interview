# Tools and the structured decision in one call (M05-T02, REA-40)

A throwaway, isolated uv project. The app never imports it (M00 D1). It depends on the app itself
(like `spikes/m03-token-calibration`), so it uses the app's litellm 1.111.0 pin, the real
`InterviewDecision` strict schema and the app's offline environment. No new dependency.

Findings: [`docs/development/experiments/M05-tool-spike.md`](../../docs/development/experiments/M05-tool-spike.md).

## Keyless checks (no key, no network)

From this folder:

```sh
uv sync --locked
uv run --locked pytest -v                   # LiteLLM behavior against a loopback fake
uv run --locked python -m spike.live_smoke  # dry run: the plan and LiteLLM's capability facts
```

- `tests/conftest.py` applies the app's offline environment and installs the outbound guard. A test
  fails if anything tries to leave loopback.
- `spike/fake_server.py` is a loopback, non-streamed OpenAI-compatible endpoint. It proves what
  LiteLLM sends and how it parses the answer. It proves nothing about a provider.

## Fixtures for T06

`fixtures/*.json` are hand-built non-streamed chat completions in OpenAI's wire format (Baseten's
Model API uses the same format): `tool_call`, `decision`, `mixed` (content and a tool call),
`malformed_arguments` (cut-off JSON) and `two_tool_calls`. `tests/test_parsing.py` shows what
LiteLLM 1.111.0 makes of each one. T06 copies them into the app's tests; nothing imports them from
here.

## Paid smoke (needs explicit approval for each run, per provider)

```sh
uv run --locked python -m spike.live_smoke --allow-paid [--providers openai baseten]
```

- It needs `--allow-paid`, the key in `APP_OPENAI_API_KEY` / `APP_BASETEN_API_KEY` and an
  interactive `yes`. Before you type `yes`, it shows the models, the number of calls and the output
  cost ceiling.
- Five calls per provider, synthetic prompts, `max_tokens=1024`, no retries. The probes are listed
  in `spike/live_smoke.py`.
- The results go to `results/` (gitignored): numbers, codes, enums and model names only. Never
  prompt or answer text, tool arguments, provider error text or the key.
- Do not paste a key into a command that gets logged. Read it from a file you control instead.
