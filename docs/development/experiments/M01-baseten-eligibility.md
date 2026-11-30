# M01 Baseten Model API eligibility spike

Task: [REA-39 · M01-T09](https://linear.app/ready-indeed/issue/REA-39/m01-t09-baseten-model-eligibility-spike).
Decisions: M01 Technical Decisions D2, D9, D10, D11, D12, D13; M00 D1 and D10. Run on 2026-11-29.

**Status: approved on 2026-11-30 (REA-76).** The developer approved the default model below and
`reasoning_effort="none"` for the Baseten `baseline_response` task; findings L1–L5 are recorded in
the M01 Technical Decisions document (D11 amendment, D19a). The default model's own live run took place
on 2026-11-30 with explicit approval (REA-16); see "Paid run 2".

## Summary

- **`APP_BASETEN_MODEL` default: `deepseek-ai/DeepSeek-V4.1-Flash-1017`.** Approved on 2026-11-30 and set
  in REA-76. Its own live run on 2026-11-30 passed all five calls. See "Paid run 2".
- **Every DeepSeek and GLM model on the Model API is eligible for M01.** Every one streams and is priced in
  LiteLLM 1.111.0's local map. Four of them are retired on 2026-12-18, so they cannot be the default.
- **One paid run took place, with explicit approval:** 4 calls to `deepseek-ai/DeepSeek-V4-Flash-0731`, about
  $0.00016 in total. It verified:
  - streaming
  - provider usage in the stream, including reasoning tokens
  - separate reasoning deltas
  - `reasoning_effort="none"`
  - a valid `json_schema` answer
  - that `parallel_tool_calls=false` is accepted

  It did not verify tool calling: the model answered in text.
- **LiteLLM 1.111.0 behaves differently for `baseten/` than for `openai/` in five ways that affect T10 and
  M05** (findings L1–L5). The most important one: **`max_retries=0` is silently dropped, and every
  transient error becomes 3 HTTP attempts.**

Spike code: [`spikes/m01-baseten-eligibility/`](../../../spikes/m01-baseten-eligibility/), 68 keyless tests.

## Environment and versions

| Item | Value |
|---|---|
| litellm | **1.111.0**: the M01 D2 candidate, because T02 has not merged an app pin. It is the M00 D10 approved exception (GHSA-w5h5-479w-p5hx). sdist `sha256:8299dd2b…2a9fad`, the same hash as in the M00 spike |
| Resolution | `exclude-newer = 2026-11-21`, the same cutoff as `spikes/llm-compat`; litellm is exempt up to 2026-11-25 02:00 UTC. 68 packages. Every version equals the M00 lock except httpx (0.28.1 here, 0.29.0 there; this project does not pull in the app's dev group) |
| Python / uv | CPython 3.14.10, uv 0.13.x, macOS arm64 (one machine) |
| Offline env | M00 D10 variables set before `import litellm`; `BASETEN_API_KEY` and `BASETEN_API_BASE` removed |

## Sources

- Baseten Model API docs (read 2026-11-29):
  - [overview and model table](https://docs.baseten.co/inference/model-apis/overview.md)
  - [pricing and limits](https://docs.baseten.co/inference/model-apis/pricing-and-limits.md)
  - [reasoning](https://docs.baseten.co/inference/model-apis/reasoning.md)
  - [structured outputs](https://docs.baseten.co/inference/structured-outputs.md)
  - [function calling](https://docs.baseten.co/inference/function-calling.md)
  - [streaming](https://docs.baseten.co/inference/streaming.md)
  - [chat completions schema](https://docs.baseten.co/reference/inference-api/chat-completions.md)
  - [deprecations](https://docs.baseten.co/inference/model-apis/deprecation.md)
  - [pricing](https://www.baseten.co/pricing/)
- [LiteLLM Baseten provider docs](https://docs.litellm.ai/docs/providers/baseten), plus the installed 1.111.0
  source (`litellm/llms/baseten/chat.py`, `main.py`, `litellm_core_utils/get_llm_provider_logic.py`) and
  its bundled `model_prices_and_context_window_backup.json`.
- The keyless tests in the spike, and the one approved paid run.

## Value labels

The table uses three labels:

- **[D] verified (docs):** stated in the Baseten docs or in LiteLLM's local map. The `Source` notes say which.
- **[L] verified (live run):** observed in the paid run on 2026-11-29.
- **[U] unverified:** not stated or not observed.

"pending" means no live run happened for that model.

LiteLLM's *client* behavior (what it sends and how it maps responses) was verified by keyless tests against a
loopback fake server. That is a fact about LiteLLM, not about a model, so it is listed separately as findings
L1–L5.

## Candidates

The candidates are the DeepSeek and GLM models in Baseten's Model API table on 2026-11-29.

The following are left out:

- **LiteLLM's `*-latest` aliases** (`baseten/deepseek-flash-latest`, `baseten/glm-latest` and others). Their
  target changes without notice, and a session must never change model silently.
- **Entries that are still in the LiteLLM map with a past `deprecation_date` of 2026-10-16.** Baseten's table
  no longer lists them. They are `deepseek-ai/DeepSeek-V3-0324`, `deepseek-ai/DeepSeek-V3.1`,
  `deepseek-ai/DeepSeek-V4-Pro` (undated; the dated `DeepSeek-V4-Pro-0813` is a candidate),
  `zai-org/GLM-4.6`, `zai-org/GLM-4.7` and `zai-org/GLM-5`.

Context and max output are given as "docs / LiteLLM map", in tokens. Prices are USD per 1M tokens, input /
cached input / output. The LiteLLM map prices equal the Baseten pricing page for every row.

| Model (`baseten/…`) | Baseten deprecation | Streaming | Usage in final stream chunk (`include_usage`) | Structured output (`json_schema`) | Tool calling | `parallel_tool_calls=false` | Context | Max output | LiteLLM pricing | Reasoning, and effect on `max_output_tokens=1024` / 45 s first chunk | Live TTFT |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `deepseek-ai/DeepSeek-V4-Pro-0813` | – | [D] | [D]; live pending | [D] | [D] | [U] (field exists; per-model support not stated) | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 1.32 / 0.132 / 3.96 | [D] on by default; `reasoning_effort` none/low/high/max. Effect on 1024: pending | pending |
| `deepseek-ai/DeepSeek-V4-Flash-0731` | **2026-12-18 → V4.1-Flash-1017** | [D] [L] | [D] [L] (input, output, cached=0, reasoning tokens) | [D] [L] (valid, matches schema) | [D]; [U] live (with `tool_choice=auto` the model answered in text) | [U] docs; [L] accepted without error (effect not observable with 0 tool calls) | 1048k / 1048576 [D] | 384k / 384000 [D]; the request schema caps `max_tokens` at 262144 [D] | [D] 0.13 / 0.028 / 0.26 | [D] on (high); `reasoning.max_tokens` 4096 by default. [L] 65–112 reasoning tokens per short call, counted in `completion_tokens`; never hit 1024 (all `stop`). Reasoning streams first, so the first chunk comes before the first text | [L] 305–1205 ms first chunk; 305–1518 ms first text |
| `deepseek-ai/DeepSeek-V4.1-Flash` | **2026-12-18 → V4.1-Flash-1017** | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 0.30 / 0.007 / 1.20 | [D] on (high); none/low/high/max. Effect: pending | pending |
| **`deepseek-ai/DeepSeek-V4.1-Flash-1017`** (recommended) | – | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 0.30 / 0.007 / 1.20 | [D] on (high); none/low/medium/high/xhigh/max. Effect: pending | pending |
| `deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast` | – | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 0.60 / 0.014 / 2.40 | [D] as V4.1-Flash-1017. Effect: pending | pending |
| `deepseek-ai/DeepSeek-V4.1-Flash-Fast` | **2026-12-18 → V4.1-Flash-1017-Fast** | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 131k / 131072 [D] | [D] 0.60 / 0.014 / 2.40 | [D] as V4.1-Flash. Effect: pending | pending |
| `zai-org/GLM-5.2` | – | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 1.40 / 0.14 / 4.40 | [D] **off** by default (`chat_template_args.enable_thinking`). Effect: pending | pending |
| `zai-org/GLM-5.2-Fast` | **2026-12-18 → GLM-5.3-Fast** | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 2.10 / 0.21 / 6.60 | [D] on; none/low/high/max. Effect: pending | pending |
| `zai-org/GLM-5.3` | – | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 1.40 / 0.14 / 4.40 | [D] on (high); **`none` still runs at `low`**, and `enable_thinking: false` may still return reasoning. Effect: pending | pending |
| `zai-org/GLM-5.3-Fast` | – | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | 262k / 262144 [D] | [D] 2.10 / 0.21 / 6.60 | [D] as GLM-5.3. Effect: pending | pending |
| `zai-org/GLM-5.3-Flash` | – | [D] | [D]; live pending | [D] | [D] | [U] | 1048k / 1048576 [D] | **262k docs / 131072 map** [D] (they disagree) | [D] 0.15 / 0.03 / 0.50 | [D] as GLM-5.3: reasoning cannot be turned off. Effect: pending | pending |

Notes on the docs sources:

- **Streaming.** The Baseten streaming page documents Chat Completions streaming for Model APIs, with no
  per-model exceptions.
- **Usage in the final stream chunk.** The request schema says `include_usage: true` returns usage "in the
  final chunk". The schema also lists `default: true`. Whether usage comes back without the flag is not stated
  (T10 always sends the flag, per D9).
- **Structured output.** The overview says: "All except Muse Spark Open support structured outputs and JSON
  mode." The LiteLLM map has `supports_response_schema: true` for every candidate.
- **Tool calling.** The overview says: "The language models in this table support tool calling." The LiteLLM
  map has `supports_function_calling: true` for every candidate.
- **`parallel_tool_calls`.** The request field exists and defaults to `true`. The function-calling page says
  "Check model support before requesting parallel calls", but no page lists per-model support. The LiteLLM map
  has no `supports_parallel_function_calling` flag for any Baseten model.
- **Reasoning.** Reasoning tokens count toward `completion_tokens` and are billed. Non-streamed answers return
  reasoning in `reasoning_content`. Streaming deltas are not documented; the live run shows them as
  `reasoning_content`.

## LiteLLM 1.111.0 client findings (keyless, loopback fake)

Each finding is a test in `spikes/m01-baseten-eligibility/tests/test_client_probe.py`.

**L1. `max_retries=0` is dropped for `baseten/`, so the OpenAI SDK retries twice (blocker for T10 unless
worked around).**

- `BasetenConfig.map_openai_params` copies only the parameters in its own supported list, and
  `max_retries` is not on that list.
- The OpenAI handler then falls back to `inference_params.pop("max_retries", 2)`. A 429, 500 or 503 produces
  **3 HTTP attempts**, both streaming and non-streaming, even with `num_retries=0, max_retries=0`.
- The same call to `openai/` makes 1 attempt.
- This breaks M01 D10 ("retries off at every layer; the gateway owns retries"). Combined with the gateway's
  own 2 retries, it would mean up to 9 attempts, all of them billable.
- **Workaround (verified):** pass `allowed_openai_params=["max_retries"]`. That restores a single attempt, and
  nothing extra goes on the wire.
- The D19 retries-off test should also cover `baseten`, by counting HTTP attempts rather than inspecting the
  kwargs.

**L2. With `include_usage`, LiteLLM makes up usage when the provider sends none.**

- The fake server sent no usage. LiteLLM still yielded a usage block from its local token count, and nothing
  marks it as an estimate.
- M01 D13 forbids storing an estimate as actual usage.
- In the live run Baseten sent real usage. LiteLLM's local count reports `reasoning_tokens=0` and no
  prompt details, while the run reported 65–112 reasoning tokens and `cached_tokens=0`. So the normal path is
  fine. The run predates the `usage_source` field below, so this was read from the values.
- **The two can be told apart.** After the stream ends, `CustomStreamWrapper.chunks` holds the provider chunks
  as LiteLLM parsed them, without the usage it adds itself. If none of them carries `usage`, the usage is
  LiteLLM's estimate.
  - The spike records this as `usage_source`: `provider`, `litellm_estimate` or `unknown`.
  - It gives a cost only for `provider` usage.
  - `chunks` is an internal attribute of 1.111.0, so T10 needs a test that fails if it changes.

**L3. LiteLLM can pick up a key from the wrong environment variable.**

- For `baseten/`, an **empty `api_key` falls back to `OPENAI_API_KEY`**, and LiteLLM sends that key to
  Baseten. This was verified with a synthetic value.
- Without an explicit `api_key`, LiteLLM also reads `BASETEN_API_KEY`. Without an explicit `api_base`, it
  reads `BASETEN_API_BASE`.
- T10 must refuse an empty or whitespace key before the call. D9 says a missing key gives
  `provider_key_missing`; this also covers an empty string.
- T10 must always pass `api_base="https://inference.baseten.co/v1"` explicitly, so a stray shell variable
  cannot redirect traffic.

**L4. LiteLLM rejects `parallel_tool_calls` for `baseten/`.**

- The parameter is not in `BasetenConfig.get_supported_openai_params`, so LiteLLM raises
  `UnsupportedParamsError` before sending anything.
- `allowed_openai_params=["parallel_tool_calls"]` forwards it unchanged. The live run accepted `false`.
- This matters for M05, which needs single tool calls.
- Do not use `drop_params=True`: it would drop the control silently.

**L5. Reasoning arrives as separate deltas, before the answer text.**

- `delta.reasoning_content` is separate from `delta.content`. A stream can therefore have reasoning chunks and
  no answer: with `finish_reason="length"` the answer text is empty.
- T10 has to decide two things:
  - whether a reasoning-only chunk stops the 45 s first-chunk timer (D10 says "first chunk");
  - that the retry boundary stays "before the first `TextDelta`".
- A finished stream with no text should map to an error, not to an empty assistant message.

The following was also verified:

- LiteLLM strips the `baseten/` prefix from the model.
- It sends `stream_options.include_usage`, and maps `max_tokens`.
- It forwards `response_format` (`json_schema`), `tools`, `tool_choice` and `reasoning_effort` unchanged.
- It assembles tool-call argument deltas.
- It maps errors to the D10 classes: 401 → `AuthenticationError`, 404 → `NotFoundError`, 429 →
  `RateLimitError`, 500 → `InternalServerError`, 503 → `ServiceUnavailableError`.
- The spike keeps the exception class and the status code only, never the provider's error text.

## Paid run

| Item | Value |
|---|---|
| Approval | The developer, in the REA-39 session on 2026-11-29: they got a Baseten key for "DeepSeek V4 Flash 0731" and asked for a test with it. The run was limited to that model |
| Key | `APP_BASETEN_API_KEY`, set for this one process only from a key file outside the repository. It was never printed, logged or committed; it is not in the results file (checked) |
| Calls | **4**, one model, `max_tokens=1024`, no retries (L1 workaround active), neutral prompt (web caching), no interview or private data |
| When | 2026-11-29 13:49 UTC, one run from one machine. The latencies are indicative only |

| Call | First chunk ms | First text ms | Total ms | Finish | Input | Output | of which reasoning | Cached | Result | Est. cost USD |
|---|---|---|---|---|---|---|---|---|---|---|
| default reasoning | 1205 | 1518 | 1682 | stop | 25 | 125 | 93 | 0 | text | 0.00003575 |
| `reasoning_effort="none"` | 305 | 305 | 611 | stop | 25 | 30 | 0 | 0 | text, no reasoning deltas | 0.00001105 |
| `json_schema` | 489 | 1282 | 1593 | stop | 25 | 175 | 112 | 0 | valid JSON, matches the schema | 0.00004875 |
| tools, `tool_choice=auto`, `parallel_tool_calls=false` | 498 | 752 | 999 | stop | 314 | 101 | 65 | 0 | text answer, **0 tool calls** | 0.00006708 |
| **Total** | | | | | 389 | 431 | 270 | | | **0.00016263** |

- The cost estimate uses the list price from LiteLLM's local map: $0.13 input and $0.26 output per 1M
  tokens. Reasoning tokens are billed as output. No input was cached, so the cached rate did not apply.
  The probe now prices cached input at the cached rate.
- The provider's own invoice was not checked.
- The tool call is now forced in `spike/live_probe.py` (`tool_choice` names the function), so the next run
  checks tool calling. That run needs its own approval.
- The run above used `tool_choice="auto"` and predates two fields: `tool_choice` and `usage_source`. Every row
  in later results files records both.

## Paid run 2: the default model (2026-11-30, REA-16)

| | |
|---|---|
| Approval | The developer, in the REA-16 session on 2026-11-30: "option (b), 5 calls, V4.1-Flash-1017" |
| Model | `deepseek-ai/DeepSeek-V4.1-Flash-1017`, LiteLLM 1.111.0, `max_tokens=1024` |
| Calls | 5, exactly as planned; no retries |
| Cost | about $0.00079 in total (list price × provider-reported usage) |
| Results file | `spikes/m01-baseten-eligibility/results/baseten-smoke-20261130T084054Z.json` (gitignored, local only) |

The fifth call, `decision_schema`, was added for M02 (REA-16). It sends a strict schema shaped like the M02
decision: closed string enums, an integer enum, a nullable field, a nested list of objects, `maxLength: 40`
on a note and `maxItems: 2` on the list.

| Call | First chunk ms | First text ms | Finish | In | Out | Reasoning | Result |
|---|---|---|---|---|---|---|---|
| `text_default` | 2827 | 2836 | stop | 51 | 71 | 39 | text |
| `text_reasoning_none` | 632 | 632 | stop | 26 | 43 | 0 | text, no reasoning |
| `json_schema` | 758 | 1262 | stop | 113 | 120 | 79 | parses, matches the schema |
| `tool_no_parallel` | 459 | – | tool_calls | 331 | 117 | 76 | 1 forced tool call, valid arguments |
| `decision_schema` | 732 | 1071 | stop | 326 | 97 | 45 | parses, matches the shape, within the limits (note 33 characters, 0 updates) |

What it shows:

- **Strict JSON schema output works on the default model**, including the M02 decision's shapes. This
  answers the M02 "Open for humans" question about Baseten structured output, for this model.
- **A forced tool call works with `parallel_tool_calls=false`** (via `allowed_openai_params`, L4): one call,
  valid arguments. Whether `false` is *enforced* is still unverified: one forced call cannot show it.
- **`reasoning_effort="none"` works on this model:** 0 reasoning tokens, first chunk 632 ms instead of
  2827 ms with default reasoning.
- Usage came from the provider on every call (`usage_source = provider`); cached input tokens were 0.
- **Not shown:** whether `maxLength` and `maxItems` are *enforced*. The model stayed inside both limits on
  its own, so the run cannot tell enforcement from compliance (M02 spec Q3). Testing that needs a prompt
  that pushes past the limit, and its own approval.

## Recommendation (approved on 2026-11-30)

**`APP_BASETEN_MODEL = deepseek-ai/DeepSeek-V4.1-Flash-1017`**, for all three profiles (D11: one model per
provider by default).

Why this model:

- **It stays available.** It is a dated snapshot with no planned deprecation. It is also Baseten's own
  replacement for both V4-Flash-0731 and V4.1-Flash, so the slug should not change behavior quietly.
- **Its reasoning can be turned off.** `reasoning_effort="none"` is documented for it. The GLM 5.3 family
  cannot go below `low`, which makes the 1024-token budget risk permanent there.
- **It is cheap enough.** $0.30 / $1.20 per 1M tokens. GLM-5.3-Flash is cheaper ($0.15 / $0.50), but its
  reasoning cannot be turned off and its max output differs between the docs and the LiteLLM map.
- **Its capabilities are all documented and mapped:** streaming, `json_schema`, tool calling, priced in
  LiteLLM.
- **It is the closest to what was measured.** The live run used its predecessor, V4-Flash-0731.

Alternatives:

| Model | Why not the default |
|---|---|
| `deepseek-ai/DeepSeek-V4-Flash-0731` | the cheapest model and the only one measured live, but it is retired on 2026-12-18 |
| `zai-org/GLM-5.3-Flash` | a cheaper fallback; reasoning cannot be turned off |
| `deepseek-ai/DeepSeek-V4-Pro-0813` | higher quality is likely but unmeasured, at about 4× the price |

No answer-quality comparison was made. The M01 baseline eval decides quality.

Adjustments for T10, approved on 2026-11-30 and implemented in REA-76:

1. **Timeouts: no change.** The first chunk arrived in 0.3–1.2 s, against a 45 s limit.
2. **`max_output_tokens=1024`: keep it.** Short calls used at most 175 output tokens, 112 of them reasoning.
   Longer interview contexts may reason more; that is unmeasured.
3. **`reasoning_effort="none"` for the Baseten `baseline_response` task (approved).** In the live run it cut
   the first chunk from 1205 to 305 ms and the output from 125 to 30 tokens. It also removes the risk that
   reasoning exhausts the budget.
   - It amends D11, which says not to send `reasoning_effort` in M01. That rule still applies to OpenAI.
   - Reasoning-only streams (L5) are still handled: they end the turn with an error, not an empty reply.
4. **L1 workaround** `allowed_openai_params=["max_retries"]` on every Baseten call, plus an attempt-counting
   test.
5. **L3 guards:** refuse an empty key, and always pass `api_key` and `api_base` explicitly.

## Open items

- ~~**Human approval is needed for:** the default model; adjustment 3 (`reasoning_effort="none"`);
  recording L1–L5 in the M01 Technical Decisions document.~~ All approved on 2026-11-30 (REA-76); L1–L5 are
  in D19a.
- ~~**A live run of the recommended model (`DeepSeek-V4.1-Flash-1017`)** has not happened.~~ Done on
  2026-11-30 (Paid run 2).
- **Unverified:**
  - `parallel_tool_calls=false` actually taking effect (a forced call works; enforcement is not shown);
  - whether strict schemas enforce `maxLength` and `maxItems` on Baseten;
  - reasoning size with long contexts;
  - usage after a cancelled stream;
  - the GLM-5.3-Flash max-output discrepancy;
  - per-model rate limits (the docs give only account tiers: 15 RPM / 100k TPM for unverified accounts,
    120 RPM for verified ones).
