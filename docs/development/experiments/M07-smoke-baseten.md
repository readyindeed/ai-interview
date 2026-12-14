# M07 baseten provider smoke (REA-104)

Status: not approved
Provider: baseten
Model: deepseek-ai/DeepSeek-V4.1-Flash-1017
LiteLLM version: 1.111.0
App version: 0.1.0
Checked at: 2026-12-14

## Approval and configuration

The developer approved keyless preparation only on 2026-12-14. No paid smoke
has run. A separate approval must name this provider, model configuration,
dataset and maximum provider attempts. A rerun needs new approval.
The versions above describe the prepared configuration, not a verified run.

Experiment: [m07_session_smoke_baseten_live.yaml](../../../evals/experiments/m07_session_smoke_baseten_live.yaml).
Fast, Balanced and Quality all use the model above. Runtime reasoning settings,
prompts, retry policy and tool permissions are unchanged; no judge is configured.

Dataset: [session/smoke](../../../evals/datasets/session/smoke/dev/cases.jsonl),
all nine synthetic scenarios, 98 scripted turns and nine explicit report requests.
Each canvas has at least five nodes. The scripts target every phase and
`estimate_capacity`, `inspect_canvas` and `add_constraint` in their allowed phases.
Pacing: 12 seconds between turns and before the report; 4 seconds between
report call starts. This is not a provider rate-limit guarantee.

## Measurements

| Field | Result |
|---|---|
| Run date / run ID / session IDs | Not run |
| Approved maximum provider attempts | Pending separate approval |
| Provider calls / retries | Not measured |
| Input / output / cached / reasoning tokens | Unknown; no run |
| Estimated cost | Unknown; no run (not zero) |
| Provider TTFT / whole-turn first token / latency | Not measured; report separately |
| Failures / error codes | No smoke observations |
| estimate_capacity | not exercised |
| inspect_canvas | not exercised |
| add_constraint | not exercised |

At least 259 logical calls are expected before tool steps, summaries and
transient retries (9 cases, 98 turns, 63 report calls; checked keylessly).
A conservative ceiling for this unchanged dataset is **1,794 provider attempts**:
98 turns times at most 5 calls (4 decisions plus 1 response), plus at most
45 summaries (5 completed phases before the final phase, per session), plus
63 report calls, all times 3 gateway attempts (initial plus 2 transient retries).
This deliberately assumes tool steps on every turn, even where no tool is offered.
No user retry, resumed job or rerun is included. This is a proposed approval
ceiling, not authorization or a measured count; cost remains unknown.

Execution is also blocked on this Windows host: `docker version` and `docker ps`
returned `Docker Desktop is unable to start` during keyless preparation.
The disposable database start was interrupted; no integration test or smoke
could run. Restore the test database before requesting paid approval.

## Capability verdicts

These are smoke verdicts, not a claim that the model is incompatible.
Existing experiment evidence in the capability YAML remains unchanged.
No capability is promoted without a recorded smoke observation.

| Capability | Smoke status | Evidence |
|---|---|---|
| structured_output | unverified | No approved smoke run |
| tool_calling | unverified | No approved smoke run |
| tools_with_structured_output | unverified | No approved smoke run |
| streaming | unverified | No approved smoke run |
| streaming_usage | unverified | No approved smoke run |
| cost_known | unverified | No approved smoke run |
| parallel_tool_calls | unverified | No approved smoke run |

After an approved run, record each observed verdict here, including unknown
usage/cost and capabilities not exercised, before updating the YAML. A
`verified` YAML record must match the provider, model, versions, checked date
and capability row in this document. Historical experiments alone cannot verify it.

## Debug traces and privacy

No smoke session was created, so there are no smoke traces to delete.
On a run, the existing session runner enables tracing and deletes that session's
traces in its `finally` block through `delete_debug_traces`. Record the counts
created, deleted and remaining for every session, including failures; require
zero remaining. Report calls write no traces. Commit neither trace payloads nor
credentials; use synthetic data and a disposable database only.

## Known limits and next step

[M05 tools](M05-tools.md) measured no automatic tool calls in 36 tool-phase
runs (38 including the spike); the [held-out review](M07-heldout-review.md)
also observed zero selection recall. This is a tool release gap, not verified
tool behavior. A tool the smoke model never requests stays "not exercised".
[REA-158](M07-decision-output-limit.md) raised the decision reserve to 2,048
and observed zero truncations in 46 component decisions; full-session/tool
quality remains unmeasured at that limit.

Checklist calibration is incomplete for all nine scenarios. Do not tune content,
prompts or models here. Record failures and link the relevant REA-157 scenario
sub-issue; humans decide release readiness. See [release record](../RELEASE-V1.md).
