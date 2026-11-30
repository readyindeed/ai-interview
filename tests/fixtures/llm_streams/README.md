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

Load script and pricing together with `app.llm.fake.load_fixture(path)`. Fixture
prices are recorded with `pricing_source = "fake-fixture"`, never as LiteLLM prices.

Error codes are the M01 D10 codes. The content is synthetic: never copy real interview text here.
