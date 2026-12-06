# M03 token-estimate calibration spike

Task: [REA-36 · M03-T08](https://linear.app/ready-indeed/issue/REA-36/m03-t08-spike-token-estimate-calibration-on-synthetic-data).
Decisions: M03 Technical Decisions D8, D9, D13 and amendment A12. Run on 2026-12-04.

**Status: recommendation only.** The spike recommends safety margins. Changing `SAFETY_MARGIN_PERCENT` in
`backend/app/context/limits.py` needs human approval (D8). No app code changed in this task; the
follow-ups REA-123 and REA-124 changed it later.

**Decision (2026-12-04, [REA-124](https://linear.app/ready-indeed/issue/REA-124), M03 A14):** option B.
`openai` goes to 15%; `baseten` stays 20% until a GLM measurement or real-session data exists;
`anthropic` and `gemini` stay 20% until M07.

## Summary

- **Every target model's window is known locally.** The two default models and all 11 Baseten Model API
  candidates have `max_input_tokens` and `max_output_tokens` in LiteLLM 1.111.0's local map. No
  `APP_<PROVIDER>_MAX_INPUT_TOKENS` setting is needed for them.
- **Tokenizer fallback.** Here "fallback" means LiteLLM counts with its default tiktoken encoding
  (`cl100k_base`), as D9 words it. This document applies that meaning to OpenAI too (decided for REA-36 on
  2026-12-04).
  - **`gpt-5.4-mini` falls back.** The app records `tokenizer_fallback = false` for every OpenAI model by
    design (`litellm_common._TIKTOKEN_NATIVE_PROVIDERS`). The difference is listed under open issues.
  - **The DeepSeek models do not fall back.** They use the DeepSeek tokenizer bundled in the LiteLLM wheel
    (vocab 129,280).
  - **The GLM models fall back.**
- **Estimates are close for streamed calls and low for structured calls.**
  - Response (streamed, no schema): ratio 0.99–1.03 on both providers.
  - Decision and summary (structured): the provider also counts the JSON schema, which the estimate does not
    see. That adds a roughly fixed 220–425 tokens.
  - On OpenAI, the structured undercount also grows with pack size: −5.2% for the long summary pack.
- **Recommended margins**, from packs at least half their budget (rule below):
  - `openai`: **15%**. Current 10% at the time. Required 5.2%. Applied in A14.
  - `baseten`: **5%**. Current 20%. Required 0%; the estimate never undercounted near budget. Not applied:
    A14 keeps 20%.

  The evidence is thin: 3 near-budget packs per model, synthetic data, one run each.
- **The margin does not bind for either default model today.** The task caps (24k / 12k / 32k) are far
  below `floor((W − R) × (1 − m))`. For example, `gpt-5.4-mini` at 15% still allows 230,329 tokens. The
  margin matters only for models whose window is near the caps, such as smaller M07 models, which were not
  measured.
- **Finding: LiteLLM made up usage in the first OpenAI run.** GPT-5.x rejects `max_completion_tokens=1`
  with a 400. LiteLLM 1.111.0 replaces that 400 with a made-up answer: its own local prompt count as
  `prompt_tokens` and `completion_tokens=0`. The first run therefore measured nothing for OpenAI.
  - The spike now refuses such usage (`usage_note = "litellm_synthetic"`).
  - OpenAI was measured again with the app's own output limits.
  - The app had the same problem: [REA-123](https://linear.app/ready-indeed/issue/REA-123), fixed by M03 A13.

## Method

- **Spike:** [`spikes/m03-token-calibration/`](../../../spikes/m03-token-calibration/). It is a separate uv
  project that depends on the app (editable path dependency). The app never imports it.
- **Packs:** 9 synthetic packs, short, medium and long for each of decision, response and summary
  (`data/pack_set.json`). They are built with the app's own builders: `decision_pack`, `response_pack`,
  `summary_pack` and `render_pack`.
  - The scenario is `url-shortener` from this checkout.
  - The text is hand-written and synthetic (`data/conversation.json`). No real interview data.
  - Long packs stay below their task cap, so no compression runs.
- **Estimate:** the app's own path. `fit_for_gateway` → `GatewayTokenCounter` → `LlmGateway` → adapter →
  `litellm.token_counter` (local, offline, verified tiktoken cache). It is the `estimated_input_tokens` the
  app records in `context_meta`.
- **Actual:** the same rendered pack, sent through the app's `LlmGateway` with the session-provider rules
  and the task's real call shape.
  - Decision and summary are structured calls with `InterviewDecision` / `PhaseSummaryOutput`.
  - The response is a stream.
  - The actual value is the provider's reported `input_tokens`, read from the gateway's attempt records.
- **Ratio** (D13): `r = estimated / actual`. Below 1 means the estimate undercounted.
- **Margin rule** (decided for REA-36 on 2026-12-04):
  - Required margin: `m ≥ 1 − min(r)`, over packs whose estimate is at least 50% of their input budget.
  - Recommendation: the required margin + 5 points of buffer, rounded up to a multiple of 5.
  - No recommendation with fewer than 3 such packs.
  - Small packs are left out because their low ratio is the fixed schema overhead, which is negligible near
    a window. It is reported separately as the "actual − estimated" residual.

## Environment

| Item | Value |
|---|---|
| litellm | 1.111.0 (the app pin; the spike resolves the app's lock cutoffs) |
| Python / OS | CPython 3.14.10, Windows 11 (one machine) |
| App commit | `fc5150b` (`main` after REA-50), plus this branch's spike only |
| Prompts | `decision@3`, `response@3`, `summary@1` from this checkout |

## Keyless results (offline, no key)

Command: `uv run --locked python -m spike.keyless_report`. The tests run under an outbound-connection
guard.

| Provider | Model | max_input_tokens | max_output_tokens | Tokenizer | Fallback (default tiktoken) | App `tokenizer_fallback` |
|---|---|---|---|---|---|---|
| openai | `gpt-5.4-mini` (default) | 272,000 | 128,000 | tiktoken `cl100k_base` | **yes** | false |
| baseten | `deepseek-ai/DeepSeek-V4.1-Flash-1017` (default) | 1,048,576 | 262,144 | Hugging Face, vocab 129,280 | no | false |
| baseten | `deepseek-ai/DeepSeek-V4-Pro-0813` | 1,048,576 | 262,144 | Hugging Face, vocab 129,280 | no | false |
| baseten | `deepseek-ai/DeepSeek-V4-Flash-0731` | 1,048,576 | 384,000 | Hugging Face, vocab 129,280 | no | false |
| baseten | `deepseek-ai/DeepSeek-V4.1-Flash` | 1,048,576 | 262,144 | Hugging Face, vocab 129,280 | no | false |
| baseten | `deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast` | 1,048,576 | 262,144 | Hugging Face, vocab 129,280 | no | false |
| baseten | `deepseek-ai/DeepSeek-V4.1-Flash-Fast` | 1,048,576 | 131,072 | Hugging Face, vocab 129,280 | no | false |
| baseten | `zai-org/GLM-5.2` | 1,048,576 | 262,144 | tiktoken `cl100k_base` | **yes** | true |
| baseten | `zai-org/GLM-5.2-Fast` | 1,048,576 | 262,144 | tiktoken `cl100k_base` | **yes** | true |
| baseten | `zai-org/GLM-5.3` | 1,048,576 | 262,144 | tiktoken `cl100k_base` | **yes** | true |
| baseten | `zai-org/GLM-5.3-Fast` | 1,048,576 | 262,144 | tiktoken `cl100k_base` | **yes** | true |
| baseten | `zai-org/GLM-5.3-Flash` | 1,048,576 | 131,072 | tiktoken `cl100k_base` | **yes** | true |

The REA-24 comment counted "9 Baseten map entries without `max_input_tokens`" and "32 falling back". That
count covers every Baseten entry in LiteLLM's map. None of the 11 current Model API candidates is among
the ones without a window.

Local estimates of the pack set, with the input budget of the current D8 values:

| Pack | Messages | `gpt-5.4-mini` | `DeepSeek-V4.1-Flash-1017` | Input budget |
|---|---|---|---|---|
| decision-short | 2 | 2,514 | 2,551 | 24,000 |
| decision-medium | 8 | 3,566 | 3,614 | 24,000 |
| decision-long | 224 | 18,901 | 19,359 | 24,000 |
| response-short | 2 | 1,221 | 1,230 | 12,000 |
| response-medium | 8 | 2,266 | 2,293 | 12,000 |
| response-long | 96 | 8,703 | 8,900 | 12,000 |
| summary-short | 4 | 1,382 | 1,389 | 32,000 |
| summary-medium | 16 | 2,469 | 2,504 | 32,000 |
| summary-long | 346 | 25,751 | 26,411 | 32,000 |

## Keyed results (approved paid runs)

Approved by the developer on 2026-12-04:
- Both default models, 9 packs each.
- After the first run, an OpenAI-only re-run with the app's output limits.

Keys came from the local `.env` and were never printed or stored. The results files are in
`spikes/m03-token-calibration/results/` (gitignored, numbers only).

### `baseten` · `deepseek-ai/DeepSeek-V4.1-Flash-1017` (run 1, `max_output_tokens=1`)

| Pack | Estimated | Actual | Actual − estimated | Ratio | Cached | Output | Cost (USD) |
|---|---|---|---|---|---|---|---|
| decision-short | 2,551 | 2,976 | +425 | 0.857 | 0 | 1 | 0.000894 |
| decision-medium | 3,614 | 4,024 | +410 | 0.898 | 2,048 | 1 | 0.000608 |
| decision-long | 19,359 | 19,229 | −130 | 1.007 | 2,560 | 1 | 0.005020 |
| response-short | 1,230 | 1,245 | +15 | 0.988 | 0 | 1 | 0.000375 |
| response-medium | 2,293 | 2,294 | +1 | 1.000 | 512 | 1 | 0.000539 |
| response-long | 8,900 | 8,681 | −219 | 1.025 | 0 | 1 | 0.002606 |
| summary-short | 1,389 | 1,752 | +363 | 0.793 | 0 | 1 | 0.000527 |
| summary-medium | 2,504 | 2,837 | +333 | 0.883 | 1,024 | 1 | 0.000552 |
| summary-long | 26,411 | 25,919 | −492 | 1.019 | 0 | 1 | 0.007777 |

- All 9 calls ended with the provider's usage and the dated model name. There were no retries.
- Ratio over all packs: min 0.793, median 0.988, max 1.025.
- By task (min / median / max):
  - decision: 0.857 / 0.898 / 1.007
  - response: 0.988 / 1.000 / 1.025
  - summary: 0.793 / 0.883 / 1.019
- Near-budget packs (decision-long, response-long, summary-long): min 1.007. Required margin 0%.
- Median residual: decision +410, response +1, summary +333 tokens.
- Estimated cost: **$0.0189**, from LiteLLM's local prices and the provider's usage.

### `openai` · `gpt-5.4-mini` (run 2, the app's limits: decision 1024, response 1024, summary 2048)

| Pack | Estimated | Actual | Actual − estimated | Ratio | Cached | Output | Cost (USD) |
|---|---|---|---|---|---|---|---|
| decision-short | 2,514 | 2,747 | +233 | 0.915 | 2,560 | 195 | 0.001210 |
| decision-medium | 3,566 | 3,814 | +248 | 0.935 | 3,712 | 306 | 0.001732 |
| decision-long | 18,901 | 19,796 | +895 | 0.955 | 19,584 | 156 | 0.002330 |
| response-short | 1,221 | 1,218 | −3 | 1.002 | 0 | 28 | 0.001040 |
| response-medium | 2,266 | 2,269 | +3 | 0.999 | 2,048 | 28 | 0.000445 |
| response-long | 8,703 | 8,790 | +87 | 0.990 | 8,576 | 13 | 0.000862 |
| summary-short | 1,382 | 1,605 | +223 | 0.861 | 0 | 502 | 0.003463 |
| summary-medium | 2,469 | 2,734 | +265 | 0.903 | 0 | 1,153 | 0.007239 |
| summary-long | 25,751 | 27,169 | +1,418 | 0.948 | 27,008 | 1,283 | 0.007920 |

- All 9 calls succeeded. The model reported was `gpt-5.4-mini-2026-03-17`. Reasoning tokens were 0, and
  there were no retries.
- Ratio over all packs: min 0.861, median 0.948, max 1.002.
- By task (min / median / max):
  - decision: 0.915 / 0.935 / 0.955
  - response: 0.990 / 0.999 / 1.002
  - summary: 0.861 / 0.903 / 0.948
- Near-budget packs: min 0.948. Required margin 5.2%.
- Median residual: decision +248, response +3, summary +265 tokens.
- Not explained: the structured residual grows with pack size (+233 → +895 for decision, +223 → +1,418 for
  summary), while the response residual stays near zero. LiteLLM counts with `cl100k_base`, not GPT-5's own
  encoding, but that would affect the response packs too. Explaining it needs more paid calls and was not
  attempted.
- Cached input tokens come from OpenAI's automatic prompt caching across packs that share a prefix. They
  are part of `input_tokens` and do not change the ratio.
- Estimated cost: **$0.0262**.

### `openai` · `gpt-5.4-mini` (run 1, `max_output_tokens=1`): invalid, no measurement

- GPT-5.x rejects `max_completion_tokens=1` with 400 *"Could not finish the message because max_tokens or
  model output limit was reached"*.
- LiteLLM 1.111.0 (`build_output_token_limit_response`, `llms/openai/common_utils.py`) replaces that 400
  with a made-up answer:
  - **Non-streamed call:** `prompt_tokens` is LiteLLM's local `token_counter` and `completion_tokens` is 0.
  - **Streamed call:** a chunk without usage.
- The run therefore recorded:
  - decision and summary: "actual" equal to the estimate exactly (2,514 = 2,514, …, 25,751 = 25,751),
    `output_tokens = 0`, the undated model name;
  - response: no usage.
- None of it is a measurement, and it is not used above.
- Cost: **at most about $0.009**, probably close to zero.
  - LiteLLM's source says the provider bills the prompt it processed even with this 400. At LiteLLM's local
    price, a fully billed prompt would be about $0.050 for the 66,773 estimated input tokens.
  - The OpenAI usage dashboard shows **$0.03** for 2026-12-04, read by the developer and rounded to cents.
    It assumes no other OpenAI use that day.
  - Run 2 accounts for $0.0262 of that, which leaves at most about $0.009 (if $0.03 is $0.035 rounded) for
    run 1.
  - So, at least in this one run, these 400s were not billed at the full prompt price. The reading is
    rounded to cents, so this is an observation, not a rule.
- Follow-up: REA-123 makes the app record such a call with unknown usage, cost and model (M03 A13).

### Total cost

| Run | Calls | Cost |
|---|---|---|
| Baseten, run 1 | 9 | $0.0189 (measured usage × local price) |
| OpenAI, run 2 | 9 | $0.0262 (measured usage × local price) |
| OpenAI, run 1 | 9 | at most about $0.009 (dashboard day total minus run 2) |
| **Total** | 27 | about $0.049: OpenAI $0.03 (dashboard, day total) + Baseten $0.0189 |

## Recommendation (needs approval to change D8)

Decided in M03 A14 (REA-124, option B): `openai` 15%, `baseten` stays 20%. "Current" below is the value
before that decision.

| Provider | Current `m` | Required (near budget) | Recommended | Evidence |
|---|---|---|---|---|
| `openai` | 10% | 5.2% | **15%** | 3 near-budget packs of `gpt-5.4-mini`, synthetic, one run |
| `baseten` | 20% | 0% | **5%** | 3 near-budget packs of `DeepSeek-V4.1-Flash-1017`, synthetic, one run |
| `anthropic`, `gemini` | 20% | not measured | none | out of scope; M07 re-validates them |

Caveats:

- **The sample is small.** It is 3 near-budget packs per model, all built from one synthetic conversation
  in English. Real candidate text with other languages, code or long numbers can tokenize differently.
- **Only `DeepSeek-V4.1-Flash-1017` was measured on Baseten.** A GLM model counts with the `cl100k_base`
  fallback and may behave differently. Choosing a GLM model would need its own measurement before 5% is
  applied to it.
- **The margin does not bind for these models today.** For the defaults the task caps bind long before
  the margin, so lowering `baseten` to 5% or raising `openai` to 15% changes no budget today. The change
  is mainly about keeping the D8 table evidence-based.
- **The schema overhead is not in the estimate.** Structured calls cost 220–425 more tokens than the
  estimate, and on OpenAI up to 5% more for large packs. If the budget should cover that exactly, a
  separate fixed reserve for structured calls is an option. It needs its own approval.

## Open issues

- Resolved: [REA-123](https://linear.app/ready-indeed/issue/REA-123). The app stored LiteLLM's made-up usage
  for GPT-5 output-limit 400s as actual usage. Since M03 A13 it records usage, cost and model as unknown.
- **The app's `tokenizer_fallback` is false for OpenAI**, while LiteLLM counts `gpt-5.4-mini` with its
  default `cl100k_base` encoding. This document calls that a fallback, following the D9 wording. Whether
  the app's flag should change is a separate decision.
- **The issue's `max_output_tokens=1` cannot measure GPT-5.x.** Re-runs on OpenAI need the app's limits
  (`--output-limits app`) or a limit large enough for one visible token.
