# Token-estimate calibration spike (M03-T08, REA-36)

This is a throwaway, isolated uv project, and the app never imports it (M00 D1). It depends on the app as
an editable path dependency, so that it can do two things:

- count with the app's own `TokenCounter` path, and
- send calls through the app's `LlmGateway`.

The findings and the recommended margins are in
[`docs/development/experiments/M03-token-calibration.md`](../../docs/development/experiments/M03-token-calibration.md).

## Layout

| Path | What it is |
|---|---|
| `data/conversation.json` | Hand-written synthetic interview text for the `url-shortener` scenario. No real data. |
| `data/pack_set.json` | The fixed pack set: short, medium and long packs per budgeted task. |
| `spike/packs.py` | Builds each pack with the app's `decision_pack`, `response_pack` and `summary_pack`. |
| `spike/estimates.py` | The app's estimate path: `fit_for_gateway`, `render_pack` and `GatewayTokenCounter`. |
| `spike/stats.py` | The error ratio, summaries and the margin rule. |
| `spike/keyless_report.py` | Model-map facts and local estimates. Offline. |
| `spike/live_calibration.py` | The paid part. Dry run by default. |

## Keyless part (no key, no network)

From this folder:

```sh
uv sync --locked                                 # downloads packages; not runtime traffic
uv run --locked pytest -q                        # under an outbound-connection guard
uv run --locked python -m spike.keyless_report   # writes results/keyless-<time>.json
```

## Paid part (explicit approval for every run)

```sh
uv run --locked python -m spike.live_calibration [--providers openai baseten] [--output-limits one|app]
```

- Without `--allow-paid`, it prints the plan and a cost ceiling and sends nothing.
- A paid run needs all three of the following:
  - `--allow-paid`;
  - the key in `APP_OPENAI_API_KEY` or `APP_BASETEN_API_KEY`;
  - typing `yes`.
- `--output-limits one` (the default) sends `max_output_tokens=1`. GPT-5.x rejects that value, and
  LiteLLM then makes up the usage (see the experiment document). For OpenAI, use `--output-limits app`,
  which sends the app's own limits.
- Results go to `results/live-<time>.json`, which is gitignored. The file holds numbers, codes and model
  names only, never prompt or answer text and never the key.
- Do not paste a key into a command that gets logged. Read it from a file you control instead.
