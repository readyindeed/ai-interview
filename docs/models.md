# Models

V1 supports two provider families: **OpenAI** and the **Baseten Model API**. Each interview uses one provider and its models for every call it makes (decisions, replies, phase summaries and the report). The app never switches provider or model on its own.

Anthropic and Gemini follow in V1.1 (milestone M07a); this page lists their defaults once they ship.

## Profiles and defaults

The app uses three profiles: **Fast** (interviewer decisions and phase summaries), **Balanced** (the streamed replies) and **Quality** (the report). By default one model serves all three:

| Provider | Default model (Fast = Balanced = Quality) | Setting |
|---|---|---|
| `openai` | `gpt-5.4-mini` | `APP_OPENAI_MODEL` |
| `baseten` | `deepseek-ai/DeepSeek-V4.1-Flash-1017` | `APP_BASETEN_MODEL` |

To use another model:

- for every new session, set the provider's model variable in `.env` and run `docker compose up -d`;
- for one session, use **Discover** in the provider settings to list the models your key can use, and choose per profile under "Advanced: per-profile models".

A session keeps the models it started with, even if you change the settings later.

A model the app does not know the input window of needs `APP_OPENAI_MAX_INPUT_TOKENS` or `APP_BASETEN_MAX_INPUT_TOKENS` in `.env`; otherwise a session with it stops with `context_window_unknown` before any call.

## Capabilities

The app needs certain capabilities from a model, depending on the task:

| Task (profile) | Required capabilities |
|---|---|
| Interviewer decision without tools (Fast) | `structured_output` |
| Interviewer decision with tools (Fast) | `tool_calling`, `structured_output`, `tools_with_structured_output` |
| Phase summary (Fast) | `structured_output` |
| Reply (Balanced) | `streaming` |
| Report criteria and synthesis (Quality) | `structured_output` |

Each capability of a model has one of four statuses. They come from the capability records in `backend/app/llm/capabilities/`, or, for a capability without a record, from LiteLLM's bundled model data:

| Status | Meaning | What the app does |
|---|---|---|
| `verified` | An approved smoke run with this LiteLLM version showed it works. | Runs it without a warning. |
| `unverified` | There is evidence it works (a recorded experiment, or LiteLLM's model data says so), but no smoke run confirmed it. A `verified` record made with another LiteLLM version also counts as unverified. | Runs it and shows a warning. |
| `unknown` | No data. | Runs it and shows a warning. Unknown is never treated as incompatible. |
| `known_incompatible` | The provider reports that the model lacks it. | Refuses: the model is hidden in discovery, and a session with it is refused with `model_capability_missing`. |

The warnings appear in the provider settings and in the session header, and are stored with the session.

A warning means "not confirmed", not "broken". If the model really cannot do something, the call fails with a clear error (for example `decision_invalid` or `model_capability_missing`); the app never falls back to another model.

### Status of the defaults

Both default models have recorded evidence from approved paid experiments, so their required capabilities are `unverified` until the V1 smoke runs (`docs/development/RELEASE-V1.md`) record a `verified` result.

On Baseten, the tool calls are unverified in a specific way: in the recorded experiments the model called a tool when it was forced to, but did not choose to call one on its own (`docs/development/experiments/M05-tool-spike.md`). The interview still runs, but the interviewer may not use its tools.

## Usage and cost

The app records the token usage and an estimated cost of every call, retries included. Prices come from LiteLLM's bundled price list, which can lag behind the provider; a cost the app does not know is shown as unknown, never as zero. The provider's own billing is what you pay.
