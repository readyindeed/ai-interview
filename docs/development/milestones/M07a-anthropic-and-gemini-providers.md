# M07a — Anthropic and Gemini providers (V1.1): Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md` (§3; decision 20, amended 2026-12-12), `AGENTS.md`, `docs/development/ROADMAP.md` (M07a). Linear holds the tasks and the "M07a Technical Decisions" document; the provider decisions themselves stay in "M07 Technical Decisions" (D1–D6, D11, D13, amendment A13).

**Milestone prerequisite:** M07 accepted by humans (V1 released with OpenAI and Baseten).

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Why this milestone exists

On 2026-12-12 the developers decided to ship V1 with OpenAI and Baseten and to add Anthropic and Gemini after the V1 release. The work planned as M07-T01, M07-T02 and the LiteLLM capability spike moved here, together with the Anthropic and Gemini smoke runs that M07-T10 had planned.

## Roadmap scope

**Deliverables**
- LiteLLM bump and capability spike for Anthropic and Gemini; paid probes only with approval.
- Anthropic and Gemini (Google AI Studio only) behind the existing gateway: normalized structured output, streaming, tool calls, usage and errors; provider isolation, no fallback.
- Both families in the provider CHECK migration, settings, key checks, redaction, outbound tests, capability records and discovery built in M07.
- One approved smoke run per new family through the M07 session runner; the release record is updated.
- OpenAI's deferred full-session/report smoke and the non-url-shortener scenario paid smokes (REA-151, developer clarification 2026-12-14). Revalidate configuration and obtain fresh paid approval before execution. REA-104 covers Baseten/url-shortener only.

**Acceptance criteria**
- Each new family has explicitly verified eligible configurations or recorded blockers; unverified capabilities are labeled; known incompatible configurations are rejected. No silent fallback.
- Deterministic CI covers both families without keys; existing OpenAI and Baseten behavior is unchanged.
- At least one complete text session including graph, tools and explicit report per new family through approved smoke runs, or a recorded blocker.

**Learning outcome:** provider portability without automatic routing and LiteLLM behavior differences per provider.

## Issue map

| ID | Linear | Title | Was | Local dependencies |
|---|---|---|---|---|
| M07a-T01 | REA-52 | LiteLLM bump and capability spike (Anthropic, Gemini) | M07-T11 | None beyond milestone prerequisite |
| M07a-T02 | REA-61 | Anthropic adapter integration | M07-T01 | M07a-T01, M07-T03 |
| M07a-T03 | REA-69 | Gemini adapter integration (Google AI Studio) | M07-T02 | M07a-T01, M07a-T02, M07-T03 |
| M07a-T04 | REA-151 | OpenAI, Anthropic and Gemini smoke runs and release record update | part of M07-T10 | M07a-T02, M07a-T03, M07-T10 |

The scope and acceptance criteria of each issue are in Linear.

## Milestone closure

All acceptance criteria must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
