# M04 — Canvas integration: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M04); §§4–6, 9–10; decisions 22, 24–26, 29, 41, 45.

**Milestone prerequisite:** M02, M03 accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

**Deliverables**
- Approve graph library, graph schemas, revision identity and API contracts. Candidate-owned interactive nodes/edges and separate semantic projection for models.
- Debounced REST autosave, stale-write protection, immutable turn revision and graph validation. Store relational revision metadata with validated JSONB payload/version.
- Include semantic graph in task-specific context; treat labels/attributes as untrusted data. No screenshots, viewport or UI layout in model input.
- Update turn retry and evidence contracts for immutable revisions.

**Acceptance criteria**
- Candidate can edit and restore a graph; invalid references and stale writes are handled. Canvas autosave triggers no inference.
- Each submitted turn captures exact revision before invocation; retry uses original revision even after subsequent edits. Concurrent edits cannot alter a frozen snapshot.
- AI can discuss graph but cannot edit it; semantic projection excludes visual layout and is bounded by context policy.
- Test valid/invalid graphs, stale writes, snapshots, retry and untrusted labels; evaluate question relevance on incomplete and alternative designs.


**Learning outcome:** semantic graph representation, multimodal-free structured grounding and versioned evidence.

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M04-T01 | Graph schema and revision contracts | None beyond milestone prerequisite |
| M04-T02 | Canvas persistence and autosave API | M04-T01 |
| M04-T03 | Candidate-owned canvas UI | M04-T01, M04-T02 |
| M04-T04 | Turn snapshots and semantic grounding | M04-T02 |
| M04-T05 | Canvas integration tests and eval | M04-T03, M04-T04 |

## Detailed issues

## M04-T01 — Graph schema and revision contracts

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Approve graph library, node/edge schema, semantic projection, revision identifiers and REST concurrency contract.

**Acceptance criteria**

- [ ] Schema validates references and version.
- [ ] visual fields separated.
- [ ] stale-write and immutable snapshot behavior specified.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T02 — Canvas persistence and autosave API

**Dependencies:** M04-T01.

**Implementation scope:** Implement validated JSONB revisions with relational metadata, debounced save contract and stale-write protection.

**Acceptance criteria**

- [ ] Invalid graph rejected.
- [ ] stale write cannot overwrite newer state.
- [ ] save does not invoke LLM.
- [ ] graph can be restored.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T03 — Candidate-owned canvas UI

**Dependencies:** M04-T01, M04-T02.

**Implementation scope:** Implement interactive node/edge editor, local assets, debounced autosave and conflict/error feedback.

**Acceptance criteria**

- [ ] Candidate edits persist and restore.
- [ ] no AI write path.
- [ ] autosave and conflict UI tested.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T04 — Turn snapshots and semantic grounding

**Dependencies:** M04-T02.

**Implementation scope:** Freeze exact revision before inference; reuse on retry; project semantic graph into task-specific bounded context; treat labels as untrusted.

**Acceptance criteria**

- [ ] Concurrent edits do not change snapshot.
- [ ] retry uses same revision.
- [ ] no coordinates/viewport/screenshots in model input.
- [ ] AI cannot mutate graph.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T05 — Canvas integration tests and eval

**Dependencies:** M04-T03, M04-T04.

**Implementation scope:** Test valid/invalid graphs, stale writes, snapshots, retry and malicious labels; evaluate relevance on incomplete and alternative designs.

**Acceptance criteria**

- [ ] Keyless E2E integrates chat and graph.
- [ ] semantic grounding cases and results or pending status recorded.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
