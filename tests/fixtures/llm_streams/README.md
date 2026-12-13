# Fake LLM stream fixtures (M01 D15)

Curated scripts for `FakeLlmAdapter`, shared by tests and evals. Load one with
`app.llm.fake.load_stream_fixture(path)`. Each entry of `streams` is played by one
`stream()` call, in order.

```yaml
schema_version: 1
description: what this fixture is for
# Optional (REA-74). USD per token, as strings to keep the decimals exact.
# Absent: the fake model is unpriced, so every cost is null (D13).
pricing: {input_per_token: "7.5e-7", cached_input_per_token: "7.5e-8", output_per_token: "4.5e-6"}
streams:
  - events:                       # a stream: exactly one key per step
      - text: "Hello"             # TextDelta
      - pause: 0.1                # wait, in seconds (timeout tests)
      - keepalive: true           # a provider chunk without text (resets the chunk timeouts)
      - usage: {input_tokens: 12, output_tokens: 3, total_tokens: 15}
      - end: {finish_reason: stop, model_reported: fake-model}
      # - error: {code: provider_unavailable, transient: true}   # fail mid-stream
  - error: {code: provider_rate_limited, transient: true, retry_after: 2}   # refuse the call
```

A fixture may also script the structured decision calls of an M02 turn (REA-19).
They are played in their own order, one per `complete_structured()` call, then
the demo decision:

```yaml
decisions:
  - json: {intent: answer, proposed_action: ask_question, coverage_updates: [], focus_item_id: null,
           hint_level: 0, assessment_note: "...", response_brief: "..."}
    usage: {input_tokens: 300, output_tokens: 40, total_tokens: 340}   # optional
  - content: '{"intent": "answer"'   # raw text that does not parse: decision_invalid
  - content: '{"intent": "ans'        # cut off at the output limit: decision_truncated (REA-122)
    finish_reason: length             # stop (default), length, content_filter or other
  - content: ''                       # an OpenAI strict-mode refusal: decision_refused
    refused: true
  - error: {code: provider_unavailable, transient: true}
  - content: ''                       # a decision step that asks for tools (REA-88)
    finish_reason: tool_calls
    tool_calls:                       # NormalizedToolCall's fields; arguments_raw stays a string
      - {id: call_1, name: estimate_capacity, arguments_raw: '{"daily_active_users": 1000}'}
```

A tool step takes the next entry of the same list, so a tool turn is two entries: the
step with `tool_calls`, then the decision that follows the tool result. Without
`tool_calls` an entry is what it was before.

Report calls (M06, REA-73) run in parallel, so they are never taken from
`decisions`. A criterion call is answered by the id its prompt names, the same
answer each time; the synthesis by its own entry. Each entry takes the same
fields as a decision. Unscripted, a criterion gets `insufficient_evidence` and the
synthesis empty lists:

```yaml
reports:
  criteria:
    requirements:
      json: {criterion_id: requirements, rationale: "...", status: scored, score: 2,
             evidence_refs: [{kind: message, alias: M1}]}
    capacity: {error: {code: provider_timeout}}
  synthesis:
    json: {strengths: [], weaknesses: [], recommendations: []}
```

A stream step `end: {finish_reason: length}` (or `content_filter`) scripts a reply
the provider ended early: the gateway fails it with `response_truncated` (or
`content_policy`) instead of passing the `StreamEnd` on (REA-122).

Load script and pricing together with `app.llm.fake.load_fixture(path)`. Fixture
prices are recorded with `pricing_source = "fake-fixture"`, never as LiteLLM prices.

Error codes are the M01 D10 codes. The content is synthetic: never copy real interview text here.
