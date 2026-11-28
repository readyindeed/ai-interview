# `app.llm`: the AI boundary

All runtime AI inference goes through this package. Domain code (interview workflow, reports) talks to
the **gateway**. The gateway talks to one **adapter** through a port. Only the adapter knows about a
provider SDK.

```
domain code ──> LlmGateway ──> LlmAdapter (port) <── FakeLlmAdapter   (tests, M00)
                                                 <── LiteLLM adapter  (M01)
```

| Module | Role | Importable outside `app.llm`? |
|---|---|---|
| `contracts.py` | Frozen Pydantic shapes: `ChatMessage`, `LlmRequest`, `LlmResult` | yes |
| `errors.py` | `LlmError` with `kind` (`transient`, `permanent`, `invalid_request`), `ProviderMismatchError`, `AdapterError` | yes |
| `ports.py` | `LlmAdapter` Protocol: read-only `provider`, `async invoke(request)` | yes |
| `gateway.py` | `LlmGateway(session_provider, adapter)`: provider isolation, no retry, no fallback, no model swap | yes |
| `fake.py` | `FakeLlmAdapter`: scripted, deterministic, provider id always `fake` | **no**, only tests and wiring |

`tests/unit/test_llm_boundary.py` enforces the last column. It also forbids provider SDK imports
(`litellm`, `openai`, ...) outside this package.

## Rules the gateway enforces today

- One gateway per session and one provider per session. A mismatched adapter or request raises
  `ProviderMismatchError` (kind `permanent`). Nothing is rerouted.
- The request reaches the adapter unchanged. The gateway never retries and never falls back.
- A result whose `provider` is not the session's is rejected with `ProviderMismatchError`. The result
  `model` is not compared yet: real providers may return a versioned name, and M01 decides that policy.
- Error messages never contain request content.

## Where later milestones plug in

- **M01, LiteLLM adapter.** A new module in this package implements `LlmAdapter` on top of the LiteLLM
  SDK (offline-mode environment and empty callbacks, M00 decision D10). It maps LiteLLM exceptions to
  `LlmError` kinds. The gateway gains the single bounded retry policy for `transient` errors, model
  profiles and usage/cost recording. Then `contracts.py` grows usage and streaming fields. Domain code
  keeps depending on the gateway only.
- **M02, LangGraph workflow.** The interview turn graph lives in the interview module. Its nodes call
  `LlmGateway.invoke`; they never call LiteLLM or LangChain chat models directly. Graph state holds
  `contracts` values, not provider objects.

The fake stays test-only. No API route uses it, and `create_app` does not wire any gateway in M00.
