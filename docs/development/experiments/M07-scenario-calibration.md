# M07 scenario quality checks and checklist calibration

REA-154 (follow-up of REA-83). Decisions: M07 Technical Decisions D8, D10, D13 and A8, and the
REA-154 decisions approved by the developer on 2026-12-13 (recorded in the M07 Technical
Decisions document). This page records what each check covers, how the calibration is run and
its results.

**Status: the calibration run is pending.** It needs its own approval (provider, model, the
maximum number of calls). Nothing below the [Results](#results) heading has been measured yet.

## What is checked, and where

| Check | Keyless | Where | What it catches |
|---|---|---|---|
| Content lint | yes | `tests/unit/test_content_lint.py` (rules in `tests/content_lint.py`), CI `backend` job | a required checklist item with no rubric criterion in its phase; a checklist label that prescribes one product or technique; numbers in `knowledge.md` that disagree |
| Session smoke | yes | `session/smoke` (9 cases), `m07_session_smoke.yaml`, `tests/integration/test_evals_session.py` | broken wiring for a scenario: a phase, tool, finish or report step that does not work |
| Checklist calibration | **no (paid)** | `session/calibration` (18 cases), `m07_session_calibration_baseten_live.yaml` | a checklist that is too strict (a strong candidate is held to the turn limit) or too loose (a weak candidate passes) |

The fake calibration run (`m07_session_calibration.yaml`) checks only that the calibration cases
and the runner fit together: fake mode plays each turn's own script, so every exit matches by
construction.

### Content lint rules

1. **Required items have a criterion.** Every phase with a required checklist item has a rubric
   criterion in the same phase. Problem Introduction is exempt: it has no criterion by design
   (M06 A21). The content format has no link between one checklist item and one criterion, so
   the rule is per phase.
2. **Labels name topics, not one technology.** A checklist label never names a product (Redis,
   Kafka, PostgreSQL, ...). A technique (a trie, a CDN, WebSocket, a token bucket, ...) may appear
   only as an example ("such as", "for example") or beside an alternative ("a CDN or edge
   caches"). The lists are in `tests/content_lint.py`; add a term there when content starts using
   it.
3. **Checked numbers agree.** `KNOWLEDGE_CLAIMS` lists 2 to 5 calculations per scenario: the
   quoted phrases must appear in `knowledge.md`, and the stated result must match the arithmetic
   within 15 % (the text says "about"). Units are decimal. A content edit that changes a quoted
   number must update the claim, which keeps the numbers reviewed together.

All nine scenarios passed all three rules on 2026-12-13 without a content change.

## Calibration method

- **Cases.** Per scenario, one strong and one weak scripted candidate (`<scenario>-strong`,
  `<scenario>-weak`), drafted by an agent and admitted through the REA-154 PR review.
  - **Strong:** one turn in Problem Introduction and two in every other phase, which together
    cover every checklist item, required and optional, in plain candidate language. Expected exit:
    `coverage_met` in every phase.
  - **Weak:** one vague turn per phase that leaves the phase's required items open (for example
    "It should be fast and reliable and handle lots of users."). Expected exit: `turn_limit` in
    every phase, with the required items still open recorded as unmet.
- **Phase-aligned sending.** The runner sends a phase's scripted turns only while the session is in
  that phase, then the phase's filler turn until the guard ends the phase. One phase's result does
  not shift the next phase's script, so each phase is judged on its own. The weak filler is a
  vague answer for the phase; the strong filler asks which point to expand on.
- **No report.** Rubric calibration with human labels is a separate follow-up.
- **Size.** 503 turns when every phase ends as expected: 98 strong, 405 weak (45 per weak session
  at the default turn limits). At least 1,006 calls; tool steps, phase summaries and transient
  retries add calls. With `pace_seconds: 12` on Baseten, the run takes several hours.

### How to read a mismatch

- A **strong** phase that ends on `turn_limit` may mean a checklist that is too strict, but also a
  model that does not propose `advance_phase` when coverage is met. The held-out review saw the
  second one ([M07-heldout-review.md](M07-heldout-review.md)). Check the recorded unmet items: an
  empty list points to the model, not the checklist.
- A **weak** phase that ends on `coverage_met` means the model marked vague answers as meeting the
  required items: a checklist label that is too loose, or a too lenient decision. `candidate_request`
  means the model read a weak turn as a request to move on; reword the turn, not the checklist.
- Calibration changes content only. A mismatch that needs a guard, prompt or exit rule change goes
  to a human decision (REA-154 out of scope).

## Results

Pending approval. To be filled per scenario and phase: expected and actual exit, unmet items,
and per run the provider, model, LiteLLM version, calls, tokens, estimated cost (or unknown),
turn latency and failures.

## Checklist changes and decisions

None yet. Each checklist fix bumps the scenario `version` and is listed here with the run that
showed the mismatch; a mismatch left as is is listed with the decision and its reason.
