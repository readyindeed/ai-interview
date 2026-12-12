# `app.llm`: the AI boundary

All runtime AI inference goes through this package. Domain code (interview workflow, reports) talks to
the **gateway**. The gateway talks to one **adapter** through a port. Only one module knows the
provider SDK.

```
domain code ──> LlmGateway ──> LlmAdapter (port) <── OpenAIAdapter ──> litellm_common ──> LiteLLM SDK
                                                 <── FakeLlmAdapter   (APP_LLM_ADAPTER=fake, tests)
```

| Module | Role | Importable outside `app.llm`? |
|---|---|---|
| `contracts.py` | Frozen Pydantic shapes. Request: `LlmRequest` (provider, model, task, profile, `max_output_tokens`, `prompt_ref`, `correlation`). Stream: `TextDelta`, `UsageReport`, `StreamEnd`. Metadata: `AttemptRecord`. Decision steps (M05): `ToolDefinition`, `NormalizedToolCall`, `DecisionStep`; capabilities (M07 D4): `Capability`, `CapabilityStatus`, `ModelCapabilities` (one status per capability, plus warnings); `ChatMessage` carries `tool_calls` (assistant) and `tool_call_id` (`tool`) | yes |
| `errors.py` | `LlmError` with a D10 `code`, `retryable`, `user_action`, `transient`, `retry_after`; the code table `ERROR_TABLE`; `ProviderMismatchError`; `AdapterError` | yes |
| `ports.py` | `LlmAdapter` Protocol: `provider`, `name`, `stream(request)` (an async generator), `complete_structured(request, output)` (M02 D9), `complete_decision_step(request, output)` (M05 D14), `model_capabilities(model)` (M07 D4: records, then a local table), `fits_context(request)` (D16 pre-check; `None` = unknown window), `count_tokens(model, messages)` and `model_window(model)` (M03 D8, D9: local token estimate and `max_input_tokens`/`max_output_tokens`) | yes |
| `gateway.py` | `LlmGateway`: isolation, retries, timeouts, attempt records; `stream(request)`, `invoke_structured(request, schema)` and `invoke_decision_step(request, schema, tools=..., parallel_tool_calls=...)` (M05) share one attempt loop. `check_context_fit(request)` raises `context_too_large` before any call (D16). `count_input_tokens(model=..., messages=...)` and `model_window(model)` serve the M03 context budget for the session's models only (local, no attempt record). `GatewayFactory` is the type the app builds a gateway per turn attempt with: `(provider, model_config, recorder, tracer)`, where `tracer` is `None` unless debug tracing was on when the attempt started (M03 D11). `create_gateway(...)` builds one per session (in fake mode without a script it plays the built-in demo answer, REA-66); `model_capabilities(settings, provider, model)` and `model_metadata(...)` give session creation, reports, settings and discovery a model's D4 statuses (and limits and mode) without loading LiteLLM in fake mode | yes |
| `capabilities/` | M07 D4, D5 (REA-77): the Git-versioned capability records (`openai.yaml`, `baseten.yaml`, Pydantic, `schema_version: 1`; an invalid file stops startup), `resolve_capabilities` (records first, then LiteLLM's map by the A1 table) and `check_eligibility` with `required_for_task` / `required_for_profile` | yes |
| `discovery.py` | M07 D6 (REA-77): `ModelDiscoveryService`, the explicit model-list call per provider (`httpx`, `trust_env=False`, 10 s, 10 pages, one attempt) and its one-hour in-memory cache | yes |
| `model_ids.py` | M07 D1: `check_model_id`, the model ID pattern and the refused LiteLLM provider prefixes | yes |
| `profiles.py`, `retry.py` | Task → profile table (D9, D11); `RetryPolicy` (D10) | no, used by the gateway |
| `usage.py` | `estimate_cost(usage, pricing)`: the D13 cost rule (REA-74) | no, used by the gateway |
| `structured.py` | `strict_json_schema(model)`: a Pydantic model as a strict JSON schema, `$ref` inlined (M02 D9) | no, used by the gateway |
| `offline.py` | D10 offline environment and the verified tiktoken cache (REA-109); `ensure_offline_env()` applies it once per process. It includes `LITELLM_MODE=PRODUCTION` (REA-112, D10 amendment of 2026-12-02), which stops LiteLLM's import-time `load_dotenv()` from reading the repository `.env`; `tests/unit/test_llm_dotenv.py` guards it | no |
| `adapters/litellm_common.py` | The only `import litellm`: streaming loop, exception mapping, capability check, context fit (`token_counter` estimate + `max_output_tokens` ≤ `max_input_tokens`), and for the M03 budget `count_message_tokens` (local `token_counter`, with `tokenizer_fallback`) and `model_window` (`get_model_info`) | no |
| `adapters/openai.py` | `OpenAIAdapter` on LiteLLM | no |
| `adapters/baseten.py` | `BasetenAdapter` on LiteLLM (REA-76): Model API base URL, `baseten/<model>`, `allowed_openai_params=["max_retries"]` (REA-39 L1: otherwise LiteLLM drops `max_retries=0` and the SDK retries twice), `reasoning_effort="none"` for `baseline_response` (D11 amendment) | no |
| `fake.py` | `FakeLlmAdapter`, scripted, plus the YAML fixture loader. Its token estimate is a heuristic (`ceil(chars / 4)` + 4 per message, `estimator = "fake"`) and its window `FAKE_MODEL_WINDOW` (128,000 / 16,384), because fake mode never loads LiteLLM | no, only tests and wiring |

`tests/unit/test_llm_boundary.py` enforces the last column. It also forbids provider SDK imports
(`litellm`, `openai`, ...) everywhere except `adapters/litellm_common.py`.

## One call, step by step

1. The caller builds the request with `gateway.build_request(task=..., messages=..., prompt_ref=...)`.
   The task picks the profile (`baseline_response` → `balanced`), and the session's `ModelConfig` picks
   the model for that profile. By default one model serves all three profiles.
2. Optionally `await gateway.check_context_fit(request)` (the baseline does): the adapter estimates the
   input tokens locally; if they plus `max_output_tokens` exceed the model's window it raises
   `context_too_large`. Unknown window → no pre-check. Known window but the local token count fails →
   `internal_error` (the check is never skipped silently).
3. `gateway.stream(request)` checks that provider, profile and model are the session's. Anything else
   is rejected before a call: no rerouting, no model swap, no fallback provider.
4. The adapter streams `TextDelta` and `UsageReport` events, then `StreamEnd`. Usage is sent as soon
   as the provider reports it (before that chunk's text; again only if it changes, the last one counts),
   so an attempt that fails or is cancelled afterwards still records it. A provider chunk with neither
   text nor new usage becomes `ProviderChunk`, which only the gateway sees.
5. The gateway passes `TextDelta`, `UsageReport` and `StreamEnd` through and writes one `AttemptRecord`
   per attempt to its `recorder`. Callers iterate inside `contextlib.aclosing(...)`, so a cancelled
   caller closes the provider stream at once. `AttemptRecord.call_id` becomes the `llm_calls` row id.
   With an optional `tracer` (M03 D11, REA-46), the same shielded task then hands it an
   `AttemptTrace`: the request as sent, the answer text as far as it got, and for a structured answer
   that failed its schema the validation errors (location, message and type, **never the input
   values**: `str(ValidationError)` quotes them, shortened, which exact-match redaction cannot catch)
   plus the raw answer. Without a tracer no answer text is kept. A failing tracer logs
   `llm_attempt_trace_failed` (type only) and never fails the call.
6. A refusal before any call (`LlmError.before_call`: a missing or blank key, or a request for another
   provider) is not a provider attempt, so it gets **no** `AttemptRecord` and no `llm_calls` row (D5,
   REA-113). It shows up in the turn's `error_code` and in an `llm_call_refused` log line with the
   correlation IDs. Writing a row with unknown usage would mark the session totals as partial for good,
   although every real call was measured. Only an adapter that has yielded nothing can refuse: an
   error after any provider chunk is always recorded.

## Retries and timeouts (D10)

Only the gateway retries. LiteLLM and the OpenAI SDK get `num_retries=0` and `max_retries=0`, and a
loopback test counts the HTTP requests to prove one call is one request.

- **When:** only for transient errors (`provider_rate_limited`, `provider_unavailable`, and
  `provider_timeout` when the provider SDK raised it, for example a connect timeout) and only **before
  the first `TextDelta`**. After text has reached the caller, any error becomes `stream_interrupted`
  and is not retried: a retry would repeat text the user already saw. Three codes keep their own
  name after text: `provider_timeout` (REA-113), and `response_truncated` and `content_policy` for a
  stream the provider ended on purpose (REA-122, below).
- **A stream that ends early (REA-122, approved 2026-12-03).** `StreamEnd.finish_reason = length`
  fails the attempt with `response_truncated` (retryable by the user); `content_filter` with
  `content_policy` (not retryable, `edit_input`). No `StreamEnd` is passed on, so the caller treats
  the call as failed and commits nothing. Neither is retried automatically. This applies to every
  stream: the M02 response, the M01 baseline and the eval response arms. `other` (for example
  `tool_calls`, which no call asks for) still ends normally.
- **How long:** at most 2 retries. Full jitter: retry *n* waits a random time in
  `[0, min(8 s, 1 s · 2^(n-1))]`. A provider `Retry-After` replaces it, capped at 20 s. No retry
  starts if it would end more than 30 s after the first attempt.
- **Timeouts:** 45 s to the first chunk, 30 s between chunks, 120 s per attempt. "Chunk" means a
  provider chunk, not only text: `ProviderChunk` resets the timer, so role-only or keep-alive chunks before
  the first text do not cause a timeout. A gateway timeout is `provider_timeout` (retryable: the user
  may press Retry) and is **never retried automatically** (REA-113, amending D10). Each one fires at
  30 s or later, so the 30 s budget never left room for a retry; and waiting another 45 s inside the
  turn is worse than an immediate Retry button. Rejected alternatives: counting only the backoff waits
  against the budget (a turn could then run past 90 s), or a first-chunk timeout under 30 s (too short
  for slow-starting reasoning models).
- **`Retry-After`:** seconds, `retry-after-ms`, or an HTTP date (converted to the seconds left, 0 if past).
- **Not transient:** quota exhausted (`insufficient_quota` is a 429 at OpenAI, but retrying cannot
  help), auth, permission, model not found, bad request, context too large, content policy.

Alternatives considered: retrying inside LiteLLM (`num_retries`) would stack with the gateway and the
SDK, and cannot tell "before" from "after" the first delta. Resuming a cut stream is not possible with
these APIs (architecture: no resumable token stream).

## Structured calls (M02 D9, REA-19)

`gateway.invoke_structured(request, schema)` makes one **non-streamed** call that must answer with
`schema`'s strict JSON schema, and returns the parsed model. The M02 decision call uses it with
`InterviewDecision`.

1. **Before any call:** the session's provider and model (as `stream`), then the model's
   `structured_output` capability through `check_eligibility` (M07 D5, A1): `known_incompatible`
   raises `model_capability_missing` (not retryable, no record), `unverified` is allowed, `unknown`
   is allowed with the warning `llm_capability_unverified`.
2. **The schema** comes from `structured.strict_json_schema`: every field required (an optional value is
   `null`), `additionalProperties: false` everywhere, `$ref` inlined, limits (`maxLength`, `maxItems`)
   kept. The adapter sends `response_format={"type": "json_schema", ..., "strict": true}`. There is no
   fallback to JSON mode or prompt-only JSON, and no `tools` argument.
3. **The attempt** runs through the same loop as `stream` (`_attempts` / `_recorded`): retries of
   transient errors, the recorded `AttemptRecord` (`stream=False`, `response_format=json_schema`),
   pre-call refusals without a record. One limit covers the whole call, `Timeouts.structured_seconds`
   = 45 s (decided on 2026-12-02): a non-streamed answer has no first chunk to wait for separately. A
   timeout is not retried automatically (REA-113).
4. **Parsing** happens in the gateway, never in the adapter. The adapter returns the raw text, the
   provider's `finish_reason` and whether the model refused (`message.refusal`; the refusal text is
   not kept). The gateway checks, in this order (REA-122, approved 2026-12-03):

   | Answer | Code | Retryable | User action |
   |---|---|---|---|
   | refused | `decision_refused` | no | `edit_input` |
   | `finish_reason = content_filter`, even if it parses | `content_policy` | no | `edit_input` |
   | does not parse, `finish_reason = length` | `decision_truncated` | yes | `retry` |
   | does not parse, any other or no finish reason | `decision_invalid` | yes | `retry` |

   An answer that parses at `length` is used: its last token closed the JSON. There is no repair
   call and no automatic retry. The attempt keeps its usage (the provider answered and was paid),
   and the code is its `llm_calls.error_code` and the `error_code` of its `llm_call_finished` log
   line. None of them quotes the model's output.

**Usage of a non-streamed response (D13).** litellm 1.111.0 puts `0/0/0` usage in place of usage the
provider did not send. A request always has input, so an all-zero count is reported as unknown; a
loopback guard test fails if a LiteLLM upgrade changes this. The provider's model name comes from
`_hidden_params["provider_response_model"]`, without the provider prefix LiteLLM adds for `baseten/`.

**The output-limit 400 (REA-123, M03 A13).** GPT-5.x rejects a call with a 400 when the output budget
cannot fit one visible token, for example when reasoning uses all of it. litellm 1.111.0
(`build_output_token_limit_response`) does not raise that 400. It makes up an answer:

| Call | LiteLLM's answer | The adapter reports |
|---|---|---|
| non-streamed (decision, summary) | `finish_reason = length`, empty content, its local prompt count as `prompt_tokens`, 0 output tokens, the requested model name | `finish_reason = length`, usage and model unknown |
| streamed (response) | one `length` chunk, no usage, the requested model name | `length`, no `UsageReport`, model unknown |

The rule is about the data, not the error text: a real provider that stops at `length` has
produced at least one output token and reports it (with `include_usage` also in a stream). So
`length` with 0 output tokens, or a stream that is only a `length` end with neither text nor
provider usage, is not a measurement. The gateway then fails the attempt with the existing code,
`decision_truncated` or `response_truncated` (retryable): the answer did stop at the output limit.
The adapter logs `llm_output_limit_synthesized` (model, `stream`, no content) to name the cause.
Usage and cost are unknown, never the local count. In the one REA-36 run these 400s were not
billed at the full prompt price (a cents-rounded dashboard reading), so the local count would
overstate them. A loopback guard test fails if a LiteLLM upgrade changes this.

## Decision steps with tools (M05 D4, D14; REA-70)

`gateway.invoke_decision_step(request, schema, tools=[...], parallel_tool_calls=False)` is the
structured call plus tools: **one** non-streamed call carries both the tools and the strict
`response_format` (D4). It returns a `DecisionStep`: either `tool_calls` (provider id, name, raw
argument string) or a `decision` validated against `schema`, never both. The T07 loop calls it once
per iteration and once more to finalize; parsing the arguments is the T07 executor's job.

1. **Before any call.** The session's provider, model and profile; task `decision` only. Then
   `adapter.model_capabilities(model)` (M07 D4, A1; see "Capabilities" below) through
   `check_eligibility`:

   | Capability | Checked when | `known_incompatible` | `unverified` | `unknown` |
   |---|---|---|---|---|
   | `structured_output` | always | `model_capability_missing` | allowed | allowed, warned |
   | `tool_calling`, `tools_with_structured_output` | tools offered | `model_capability_missing` | allowed | allowed, warned |
   | `parallel_tool_calls` (optional) | tools offered | flag not sent | flag sent | flag not sent |

   `model_capability_missing` is not retryable, writes no `llm_calls` row and logs
   `llm_capability_missing`. Every `unknown` capability of a step goes into one
   `llm_capability_unverified` warning. Nothing is switched: no other profile, model or provider.
   Until M07 (M05 D14) LiteLLM's map saying "no" refused the step; since A1 it is `unknown`.
2. **What is sent.** `tools` replaces any on the request. An empty list sends no `tools` key
   (tool-less phases, finalization). Each tool goes out as an OpenAI `function` with `strict: true`.
   `parallel_tool_calls` is sent only with tools and only when its status is `verified` or
   `unverified` (M07 A1; REA-70): `gpt-5.4-mini` gets `false` (its map says yes), the Baseten
   default model gets nothing (no source says yes; REA-40). If a provider sends several calls anyway, they come back in
   order. `tool_choice` is never sent: the model decides.
3. **Retries and records.** The M01 attempt loop, unchanged: a retried step is still one step, each
   attempt is one `llm_calls` row. Its `params` add `tools_offered`, `parallel_tool_calls` (as sent)
   and `capabilities` (as checked); other calls' `params` are unchanged. Usage is as the provider
   reported it, so it includes the tool definitions' tokens (REA-40 measured +306 and +542 input
   tokens); unknown stays unknown. `DecisionStep.llm_call_id` names the attempt's row (T08's
   `tool_executions.llm_call_id`).
4. **Reading the answer.** In this order (REA-122, agreed for REA-70):

   | Answer | Result |
   |---|---|
   | refused | `decision_refused` |
   | `finish_reason = content_filter` | `content_policy` |
   | tools offered, tool calls, `finish_reason = length` | `decision_truncated` (a cut-off call is never handed on) |
   | tools offered, a tool call without id or name | `decision_invalid` |
   | tools offered, tool calls | the calls; any content goes only to the debug trace (D4) |
   | otherwise | the M02 parse: a decision, else `decision_truncated` after `length`, else `decision_invalid` |

   A step that offered **no** tools must parse as a decision. Tool calls in it come back as
   `ignored_tool_calls`, so T07 can record them (`tool_budget_exhausted` or
   `tool_not_allowed_in_phase`, D3/D13). `finish_reason = tool_calls` is reported as such for a
   decision step; other calls still map it to `other`.

**Tool messages.** A later step sends the model's calls back as an assistant `ChatMessage` with
`tool_calls`, and each result as a `tool` message with its `tool_call_id`. The adapter writes them in
the OpenAI wire format; a plain message is still only `role` and `content`. `stream` and
`invoke_structured` refuse a request that carries tools (D2: the response model never gets any).

Raw arguments, like answer text, never reach a log line or an `llm_calls` row.

## Usage and model, as the provider reported them (D13)

LiteLLM rewrites the stream: without provider usage it invents a block from a local token count, it
fills missing fields with `0`, and it replaces the provider's dated model name with the requested
one. The adapter therefore reads usage from the provider's own chunks
(`CustomStreamWrapper.chunks`) and the model from `_provider_response_model`. Both are internal to
litellm 1.111.0; tests fail if they change. When either is missing the value is unknown (`None`), never
an estimate. Unknown is not zero.

## Cost estimate (D13, REA-74)

Each adapter answers `pricing(model)` from a local table: the LiteLLM adapters read LiteLLM's local
cost map (`litellm_common.model_pricing`, no network), the fake returns the prices it was given (a
fixture's `pricing` section) or none. A model missing from the map, or whose input or output price
is missing or zero, is **unpriced** (`None`), never free.

The gateway applies `usage.estimate_cost` to every attempt and puts `estimated_cost_usd` and
`pricing_source` on its `AttemptRecord`:

```
(input − cached) × input price + cached × cached price + output × output price
```

Cached tokens are part of `input_tokens` and reasoning tokens part of `output_tokens`, so neither is
added twice. Without a cached price the input price applies. Any missing count (including cached),
no usage or no price gives `None`. The result is rounded half up to 6 decimals (`numeric(12,6)`).

Why here and not in the recorder: code outside `app.llm` may import only `contracts`, `errors`,
`ports` and `gateway`, and only `litellm_common` may import LiteLLM. Why not `litellm.cost_per_token`:
it can return 0.0 for an unknown model and hides the formula; the explicit rule is testable without
LiteLLM and works in fake mode, where LiteLLM is never imported.

## Errors never carry provider text

LiteLLM exceptions are mapped to D10 codes with fixed messages (`adapters/litellm_common.py`); the
provider's error text can echo prompt content, so it is dropped. Unexpected exceptions become
`internal_error`, also with a fixed message.

## Keys

The adapter asks its `key_provider` for the key on every call. In the app that is
`app.state.credentials.key_provider(provider)` (`app/settings/credentials.py`): a key entered in the UI
(memory only) first, then the env key.
An empty or blank key raises `provider_key_missing` before any call: LiteLLM would otherwise fall back
to `OPENAI_API_KEY`. The base URL is passed explicitly, so `OPENAI_API_BASE` cannot redirect calls.

## Fake mode (D15)

`APP_LLM_ADAPTER=fake` makes `create_gateway` serve the session's provider with `FakeLlmAdapter`.
The fake answers for that provider id (so a normal OpenAI session runs without a key), but its `name`
is `fake`, and every `AttemptRecord` says `adapter = "fake"`. Scripts come from code or from the YAML
fixtures in `tests/fixtures/llm_streams/`. In fake mode LiteLLM is never imported.

**Scripted decision steps (M05 D14).** `complete_decision_step` plays the same structured list as
`complete_structured`, so one script mixes decisions and tool steps in turn order. A `FakeStructured`
with `tool_calls=(NormalizedToolCall(...),)` scripts a tool step (add content for a mixed answer, a
cut-off `arguments_raw` for malformed arguments, `finish_reason="length"` for a cut-off call); an
`LlmError` entry scripts a transient or permanent failure. `complete_structured` ignores scripted tool
calls. `capabilities=` sets what `model_capabilities` answers (every capability `verified` by default; a test sets `known_incompatible` to see a refusal). The YAML
fixtures cannot script tool calls yet.

Fake mode needs no key: `GET /api/settings/providers` reports `key_required: false`, and the UI
enables Start without one (REA-86).

**`APP_FAKE_SCRIPT` (REA-86, browser E2E only).** A fixture path, allowed only with
`APP_LLM_ADAPTER=fake` (otherwise the settings fail at startup). The lifespan loads it with
`load_fake_script` (an invalid file stops startup) into a `FakeScriptBook`, which every gateway
shares. Each session plays the fixture's streams and decisions in order from its own first call
(each list in its own order), keyed by `request.correlation.session_id`, then gets the demo decision
and answer. So every new session behaves the same, also on a rerun against a running stack.
The eval runner (REA-45) calls `load_fake_script(path, decisions=[...])` to play each case's raw
decision before the fixture's own decisions; the app passes none.
`scripts/lib/compose.e2e.yaml` sets it to `tests/fixtures/llm_streams/e2e_session.yaml`. Turn 1:
the stream breaks after text (`stream_interrupted`, retryable), the retry streams an answer with
usage and a fake price. Turn 2 (REA-38): the decision does not parse (`decision_invalid`), the retry
moves on to `requirements_clarification` with a slow answer. Turn 3: a long answer for Stop, whose
retry moves on to `capacity_estimation`.

## Where later milestones plug in

- **M05-T07 (REA-80)** calls `invoke_decision_step` from the turn graph's `decide` and `finalize`
  nodes and parses `NormalizedToolCall.arguments_raw` in its executor. **M05-T08** stores
  `DecisionStep.llm_call_id` in `tool_executions`.

- **M01-T06** persists `AttemptRecord`s and adds cost.
- **M01-T10** adds the Baseten adapter on `litellm_common` (it needs
  `allowed_openai_params=["max_retries"]`, see REA-39).
- **M02** LangGraph nodes call `LlmGateway.stream`; they never call LiteLLM or LangChain chat models
  directly. Graph state holds `contracts` values, not provider objects.
- **M03-T04 (REA-31)** `LlmGateway.model_for(task)` names the session's model for a task's profile,
  and `configured_max_input_tokens` is the `APP_<PROVIDER>_MAX_INPUT_TOKENS` setting, so
  `app.context.compression.fit_for_gateway` can compute the D8 budget. `LlmRequest.context_meta`
  is a plain JSON object the gateway never reads: it copies it into every `AttemptRecord` of the
  call (`app.llm` does not import `app.context`).

## Capabilities, eligibility and discovery (M07 D4-D7, REA-77)

**Status vocabulary (D4, A1).** Every capability (`structured_output`, `tool_calling`,
`tools_with_structured_output`, `streaming`, `streaming_usage`, `cost_known`, `parallel_tool_calls`)
has one of four statuses:

| Evidence | Status |
|---|---|
| A capability record from a smoke run (M07-T10 only), on the installed LiteLLM | `verified` |
| The same record on another LiteLLM version | `unverified`, warning "verified on LiteLLM <v>" |
| A record from an approved experiment (`source: experiment`), or LiteLLM's map says yes | `unverified` |
| LiteLLM's map says no | `unknown`, with a warning (the map is not authoritative) |
| Nothing | `unknown` |
| A provider API reports it missing (a record, `source: provider_api`) | `known_incompatible` |

**Why this shape.** The bundled LiteLLM map is a convenient local hint, not evidence about the
user's provider account, so it can never prove (`verified`) or disprove (`known_incompatible`)
anything. Alternatives considered: keeping the M05 refusal on the map's "no" (rejected in A1:
it refused models the provider can serve), and a hand-maintained catalog (rejected by the
architecture: records with evidence, not a catalog). Trade-off: a model that really cannot do
something now fails at call time with the existing controlled errors, instead of before the
session; the warnings in the settings page and the session header make that risk visible.

**Records.** `capabilities/<provider>.yaml`, validated with `extra="forbid"` and
`schema_version: 1`; read at startup (`capability_records_invalid` stops the app). A record names
its evidence (`evidence_ref`, a repository path), the LiteLLM and app versions and the date. Only
`smoke_test` may say `verified`. The V1 seeds are `unverified` and point at the M01, M02 and M05
experiment reports.

**Eligibility (D5).** `check_eligibility(capabilities, required)` returns `eligible`,
`eligible_with_warnings` or `incompatible`. Required per task: decisions, summaries and reports need
`structured_output`; a decision step with tools also needs `tool_calling` and
`tools_with_structured_output`; responses need `streaming`. Per profile: Fast needs the decision-with-
tools set, Balanced `streaming`, Quality `structured_output`. The gateway (call time), session
creation, the report request and discovery all call it; only `incompatible` refuses, with
`model_capability_missing` (A2).

**Discovery (D6).** `ModelDiscoveryService.discover(provider)` is the only outbound call outside a
turn: `GET` the provider's OpenAI-compatible model list with the key in a header, one attempt,
10 s per request, at most 10 pages (`has_more`/`after`, unverified for both providers). It hides
non-chat models by name and by LiteLLM's `mode`, and models with a `known_incompatible` required
capability. Errors: `provider_key_missing` (409), and 502 for `provider_auth_failed`,
`provider_permission_denied`, `provider_quota_exhausted` and `discovery_failed`. Baseten, whose
list endpoint is unverified, falls back to the configured model with a warning for any failure
that is not a key problem. Fake mode lists the configured model without any request. The result is
cached in memory per provider for one hour, and cleared when that provider's key changes.

**Session models (D7).** `POST /api/sessions` takes an optional `model_config {fast, balanced,
quality}`; each model is the default or in the session provider's current discovery result. The
stored `interview_sessions.model_config` is v2 (`app.interview.model_config`): the three IDs plus a
`capability_snapshot` (required statuses per profile, warnings, LiteLLM version, time). v1 rows
(no `schema_version`) stay readable.
