# M05 spike: tools and the structured decision in one call

Task: [REA-40 · M05-T02](https://linear.app/ready-indeed/issue/REA-40). Decisions: M05 Technical Decisions D4,
D13 and D14. Run on 2026-12-09.

Spike code: [`spikes/m05_tools/`](../../../spikes/m05_tools/), with 42 keyless tests. T06 builds on these findings.

## Summary

| Verdict `tools_with_structured_output` | Value |
|---|---|
| `openai` / `gpt-5.4-mini` | **verified** |
| `baseten` / `deepseek-ai/DeepSeek-V4.1-Flash-1017` | **verified**, with two open findings |

**OpenAI.** Every question has a live answer. The provider accepted `tools`, the strict `InterviewDecision`
`response_format` and `parallel_tool_calls=false` in one call. Each response carried either one valid tool call or
a valid decision. The finalization call (tool messages, no `tools`) returned a valid decision.

**Baseten.** It accepts the same combination: 5/5 calls with no error. A forced tool call came back with valid
arguments, and both tool-enabled decision calls returned valid decisions. Two findings need a human decision
before T06 and T07 (see "Open items"):

- **B1. With `tool_choice="auto"`, the model did not call the tool.**
  - It answered with a valid decision instead, although the prompt asked for two estimates.
  - That is 0 tool calls in 2 `auto` calls across REA-39 and this run.
  - Tool selection on Baseten is therefore unverified.
- **B2. The finalization call was cut off at the output limit.**
  - `finish_reason=length`: 1024 output tokens, of which 782 were reasoning (the decision task sends no
    `reasoning_effort`, so the provider default applies).
  - The content was not a valid decision. In the app this would fail the turn.
  - This is one sample, so it is not yet a rate.

Baseten does **not** fail to combine tools and `response_format`. So acceptance criterion 5 (a flagged
"cannot combine") does not apply, and no workaround was implemented.

Paid smoke: 10 calls (5 per provider), approved by the developer on 2026-12-09. Estimated cost **$0.007938**.

## Environment

| Item | Value |
|---|---|
| litellm | 1.111.0, the app's pin. The spike depends on the app (path dependency) and resolves the same set as `spikes/m03-token-calibration` |
| Schema | the app's `InterviewDecision`, through `app.llm.structured.strict_json_schema`, name `InterviewDecision`, `strict: true` |
| Tool | `estimate_capacity` with D7's arguments in OpenAI strict form (every field required, two nullable, `additionalProperties: false`). The description is a placeholder: tool descriptions are versioned prompts (T03–T07) |
| Call | non-streamed; `max_tokens=1024` (the app's decision limit); `num_retries=0`, `max_retries=0`; explicit `api_key` and `api_base`; Baseten: `allowed_openai_params=["max_retries", "parallel_tool_calls"]` |
| Reasoning | none sent for either provider, the same as the app's `decision` task. OpenAI reported 0 reasoning tokens on every call. Baseten reasoned on every call (79–782 tokens) |
| Offline | the app's `ensure_offline_env()` (M00 D10) before litellm is imported; tests run behind the outbound guard |
| Machine | Windows 11, CPython 3.14.10, uv 0.13.x, one run. The latencies are indicative only |

## Evidence labels

- **[K] verified keyless.** A loopback fake server shows what LiteLLM 1.111.0 sends and how it parses a response.
  This is a fact about LiteLLM, not about a provider.
- **[M] verified from the map.** LiteLLM's local model map.
- **[L] verified live.** The paid smoke on 2026-12-09.
- **[U] unverified.**

## Answers

### 1. Does a call with `tools` and `response_format` succeed, and does it carry either tool calls or a valid decision?

| | OpenAI | Baseten |
|---|---|---|
| Accepted | [L] 3/3 tool-bearing calls, no error | [L] 3/3 tool-bearing calls, no error |
| `auto`, prompt asking for two estimates | [L] 1 tool call, valid arguments | [L] **0 tool calls**; a valid decision instead (B1) |
| forced `tool_choice` | [L] 1 tool call, valid arguments | [L] 1 tool call, valid arguments |
| `auto`, prompt that needs no tool | [L] a valid decision | [L] a valid decision |
| Both content and tool calls in one response | not observed | not observed |

LiteLLM forwards `tools`, `tool_choice`, `parallel_tool_calls` and the `json_schema` `response_format` unchanged for
both prefixes, and strips the provider prefix from the model [K] (`test_requests.py`). A mixed response keeps both
the content and the tool calls on the message [K]. D4 then discards the content (`test_parsing.py`).

### 2. Is `parallel_tool_calls=false` accepted, and what does `supports_parallel_function_calling` report?

| | OpenAI | Baseten |
|---|---|---|
| LiteLLM forwards it | [K] yes, natively | [K] only with `allowed_openai_params=["parallel_tool_calls"]`. Without it LiteLLM raises `UnsupportedParamsError` before sending anything (REA-39 L4, still true with tools and a schema) |
| Provider accepts `false` | [L] yes | [L] yes |
| `false` is enforced | [U] the two-estimate `auto` call returned 1 call, which is consistent but does not prove enforcement | [U] no `auto` call produced any tool call; the forced call returned 1 |
| Map value / `litellm.supports_parallel_function_calling` | [M] `true` / `True` | [M] **missing / `False`** |

The helper turns a missing map value into `False`. If D4 is read literally ("sent only where the model reports
support"), Baseten never gets the flag. The spike sent it anyway: that was the developer's decision on 2026-12-09, for
this spike only. T06 needs the D4 reading decided (open item O1).

### 3. What do `supports_function_calling` and `supports_response_schema` report?

From the local map [M], in the D14 states (`test_capabilities.py`):

| Capability | OpenAI `gpt-5.4-mini` | Baseten `DeepSeek-V4.1-Flash-1017` |
|---|---|---|
| `supports_function_calling` | verified | verified |
| `supports_response_schema` | verified | verified |
| `supports_parallel_function_calling` | verified | **unverified** (missing from the map) |

D14 needs three states. The map value gives all three (`true` / missing / `false`); the `litellm.supports_*`
helpers give only two.

### 4. Are tool-call arguments a JSON string, and how are malformed arguments surfaced?

- **[K] and [L]: a string.** LiteLLM hands `function.arguments` over as the raw `str` and never parses it. Every
  live tool call (3 of 3) had a string that parsed as JSON and passed D7's bounds.
- **[K] malformed arguments arrive unchanged.** For cut-off JSON, LiteLLM raises no error and does no repair: the
  broken string comes through as is, for both prefixes (`malformed_arguments` fixture). So the gateway must parse
  the arguments itself and map a failure to `invalid_arguments` (D6).
- **[U] whether a provider actually sends malformed arguments.** No live call did. OpenAI's strict tool mode should
  prevent it; Baseten's behavior is unknown.

### 5. Does a follow-up call with tool result messages and no `tools` (the D13 finalization) return a valid decision?

The request had the original messages, then the assistant message with the model's own first tool call, then a
synthetic D5 `{ok: true, result: …}` tool message. It sent no `tools` and no `tool_choice`. The trusted
`finalize.v1.md` note was left out, because its wording belongs to T07.

- [K] LiteLLM sends the assistant `tool_calls` and the `tool` message unchanged, with no tool arguments, for both
  prefixes.
- **OpenAI [L]:** accepted; a valid decision (`answer` / `advance_phase`). It answered the `tool_auto` call.
- **Baseten:**
  - [L] accepted, with no error. It answered the `tool_forced` call, because `tool_auto` made none.
  - [U] a valid decision: the answer hit `length` at 1024 output tokens with 782 reasoning tokens, and the content
    did not parse (B2).

### 6. Does usage include the tool definitions' tokens?

**[L] Yes, for both providers.** The `decision_with_tools` and `decision_without_tools` calls sent identical
requests apart from `tools`, `tool_choice` and `parallel_tool_calls` (a keyless test checks this):

| | with tools | without | difference |
|---|---|---|---|
| OpenAI input tokens | 683 | 377 | **+306** |
| Baseten input tokens | 1120 | 578 | **+542** |

The M03 budget check (D15) must count the tool definitions. A local message-only estimate does not see them, just as
it does not see the schema (M03 token calibration).

A side observation [U]: Baseten's forced-tool call reported 770 input tokens, against 1179 for the `auto` call with
the same messages. One explanation is that the server injects the JSON schema into the prompt only when the model
may answer in text. This is not verified.

## Paid run

| Item | Value |
|---|---|
| Approval | The developer, in the REA-40 session on 2026-12-09: 5 calls per provider for `openai` and `baseten`, with the plan above |
| Keys | Set by the developer in their own shell for this one process. The spike never read, printed or stored them; the results file was checked and holds no key |
| Prompts | Synthetic only (`spike/prompts.py`), no interview or private data |
| When | 2026-12-09 10:27 UTC, one run |
| Results file | `spikes/m05_tools/results/tools-smoke-20261209T102755Z.json` (gitignored, local only) |

| Provider | Probe | ms | Finish | Kind | Calls | Valid | In | Cached | Out | Reasoning | Est. USD |
|---|---|---|---|---|---|---|---|---|---|---|---|
| openai | `tool_auto` | 3832 | tool_calls | tool_calls | 1 | args ok | 743 | 0 | 73 | 0 | 0.000886 |
| openai | `tool_forced` | 1151 | tool_calls | tool_calls | 1 | args ok | 743 | 0 | 73 | 0 | 0.000886 |
| openai | `decision_with_tools` | 1470 | stop | decision | 0 | yes | 683 | 0 | 66 | 0 | 0.000809 |
| openai | `decision_without_tools` | 1361 | stop | decision | 0 | yes | 377 | 0 | 103 | 0 | 0.000746 |
| openai | `finalization` | 1474 | stop | decision | 0 | yes | 595 | 0 | 119 | 0 | 0.000982 |
| baseten | `tool_auto` | 3308 | stop | decision | 0 | yes | 1179 | 0 | 368 | 305 | 0.000795 |
| baseten | `tool_forced` | 2170 | tool_calls | tool_calls | 1 | args ok | 770 | 512 | 368 | 189 | 0.000523 |
| baseten | `decision_with_tools` | 2155 | stop | decision | 0 | yes | 1120 | 1024 | 357 | 159 | 0.000464 |
| baseten | `decision_without_tools` | 1949 | stop | decision | 0 | yes | 578 | 0 | 268 | 79 | 0.000495 |
| baseten | `finalization` | 5041 | **length** | invalid | 0 | **no** | 910 | 512 | 1024 | 782 | 0.001352 |

Totals:

| | Calls | Input tokens | Output tokens | Est. USD |
|---|---|---|---|---|
| OpenAI | 5 | 3141 | 434 | 0.004309 |
| Baseten | 5 | 4557 | 2385 | 0.003629 |
| **Total** | 10 | 7698 | 2819 | **0.007938** |

- Every usage figure came from the provider (`usage_source=provider`). The model names the providers reported were
  `gpt-5.4-mini-2026-03-17` and `deepseek-ai/DeepSeek-V4.1-Flash-1017`.
- Costs are estimates: list prices from LiteLLM's local map times the reported usage, with cached input at the
  cached rate (`app.llm.usage.estimate_cost`). The provider invoices were not checked.
- No call failed, and nothing was retried.

## Fixtures for T06

`spikes/m05_tools/fixtures/` holds hand-built, non-streamed chat completions in OpenAI's wire format (Baseten's Model
API uses the same format). They contain no recorded response, no key and no interview data.

| Fixture | What it is | What LiteLLM 1.111.0 does with it [K] |
|---|---|---|
| `tool_call.json` | one `estimate_capacity` call, `content: null`, `finish_reason: tool_calls` | one call; arguments a `str`; `finish_reason` kept |
| `decision.json` | a valid `InterviewDecision` as content, `stop` | content unchanged; parses as `InterviewDecision` |
| `mixed.json` | the same content **and** one tool call | both kept; D4 lets the tool call win and discards the content |
| `malformed_arguments.json` | a tool call whose arguments are cut-off JSON | no error; the raw string unchanged |
| `two_tool_calls.json` | two calls, as a provider might send despite `parallel_tool_calls=false` | both kept, in order |

The live responses had the same shape as the fixtures: string arguments, `finish_reason=tool_calls`, a provider ID.
Baseten messages also carry `reasoning_content`, which the fixtures leave out. T06 copies the fixtures into the app's
tests; `tests/fake_openai.py` can serve them as `Reply(body=...)`.

## Open items

Status after the M05 review (REA-137, 2026-12-11): O1 was decided on REA-70 (the flag is sent only
where the map verifies it). O2 and O3 are still open; REA-142 measures them in the paid tool eval and
asks the developers to decide.

Status after the REA-142 dev run (2026-12-10 UTC; [M05-tools.md](M05-tools.md#o2-and-o3)):

- **O2:** 0 tool calls in 36 tool-phase runs, 0 of 38 with this spike. The cause is unknown. The
  developer decided on 2026-12-11: no runtime, prompt or reasoning change for now.
- **O3:** 3 of 82 decision attempts cut off at 1,024 output tokens, 2 of them without tools. No run
  reached the finalization, so a cut-off there is still unmeasured. Open, with this rate.

Human decisions needed before T06 or T07:

- **O1. D4 and the Baseten parallel flag.**
  - Read literally, D4 sends `parallel_tool_calls=false` only where `litellm.supports_parallel_function_calling`
    reports support. For Baseten the helper says `False`, only because the map has no value; D14 calls that
    `unverified`.
  - Options: send the flag whenever the capability is not `unsupported` (with `allowed_openai_params`), or never
    send it to Baseten and rely on D4's "execute in order until the budget runs out".
  - The provider accepts the flag (live). Its enforcement is unverified.
- **O2 (B1). Baseten tool selection with `auto`.** 0 tool calls in 2 `auto` calls. If this holds, Baseten sessions
  would use tools rarely or never.
  - This is not a "cannot combine" result: forced calls work.
  - D4 lets the model decide, and forcing a tool is not an approved option.
  - The T09 tool-selection eval should measure the rate on Baseten before a decision. Tool descriptions (T03–T07)
    may change it.
- **O3 (B2). Baseten reasoning against the 1024-token decision limit.** The finalization call spent 782 of 1024
  output tokens on reasoning and was cut off.
  - REA-118 had 23/23 valid decisions at the default reasoning, but with no tool messages.
  - Options: measure the rate in T09 first; send a lower `reasoning_effort` for Baseten decision calls (that changes
    the D11 amendment); or raise the decision output limit (a context-budget change).
  - All three need approval. Nothing was changed here.

Unverified, needing a new approved run:

- Whether `parallel_tool_calls=false` is enforced, on either provider.
- Whether a provider ever sends malformed arguments.
- Whether Baseten ever returns both content and tool calls.
- A valid Baseten finalization decision.
- The schema-injection explanation for Baseten's input-token difference.

Not in this spike, as agreed on 2026-12-09: re-validating D2 (langgraph `recursion_limit`), D5 (the 4096-byte cap)
and D12 (tool timeouts). These stay with T07.
