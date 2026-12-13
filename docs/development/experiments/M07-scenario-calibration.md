# M07 scenario quality checks and checklist calibration

REA-154 (follow-up of REA-83). Decisions: M07 Technical Decisions D8, D10, D13 and A8, and the
REA-154 decisions approved by the developer on 2026-12-13 (recorded in the M07 Technical
Decisions document). This page records what each check covers, how the calibration is run and
its results.

**Status: partly measured.** One approved run on 2026-12-13 measured 58 of the 108 expected phase
exits. A decision output limit stopped 16 of 18 sessions early (see [Results](#results)). The
remaining work is tracked in REA-157: the decision limit in REA-158, then one sub-issue per
scenario (REA-159 to REA-167), each with its own fixes and its own paid run.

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

### Run 1 (2026-12-13, REA-154)

| Item | Value |
|---|---|
| Experiment | `m07_session_calibration_baseten_live.yaml`, dev split, 18 cases |
| Provider, model | Baseten, `deepseek-ai/DeepSeek-V4.1-Flash-1017` (requested and reported) |
| Versions | app 0.1.0, LiteLLM 1.111.0, workflow `decision-first@6`, prompts `decision@6+response@5`, context `phase_summaries`, reasoning effort: provider default |
| Output limits | decision 1,024, response 1,024, summary 2,048 tokens |
| Approval | the developer, 2026-12-13: this provider and model, the 18 calibration cases, at most 1,400 calls. The developer ran the command and typed `yes` |
| Duration | 11:42 to 13:21 UTC (99 min); pacing 12 s, 329 waits, 3,948 s waited |
| Calls | 734 attempts: 347 decision, 331 response, 56 summary. No retries, no rate limits |
| Tokens | input 2,850,200, output 347,849 (229,115 of them reasoning) |
| Estimated cost | $0.795195, all of it known (LiteLLM price table, not an invoice) |
| Turn latency | min 2.2 s, median 5.3 s, max 38.0 s; first token median 5.0 s |
| Failures | 16 turns `decision_truncated` (16 of 347 decision attempts, 4.6 %); no other error |
| Sessions passed | 2 of 18 (`news-feed-weak`, `typeahead-weak`) |
| Phase exits | 55 matched, 3 mismatched, 50 not measured (the session stopped before the phase ended) |

Result file: `evals/results/20261213T114219613341Z-m07-session-calibration-baseten-live.json`
(local, not committed).

**Why most sessions stopped.** The decision call has a 1,024-token output limit. This model spends
about 750 to 785 tokens on reasoning before the decision JSON. For the successful decision calls,
output tokens were p50 668, p90 954, p99 1,003. A truncated decision fails the turn
(`decision_truncated`, retryable in the product); the runner does not retry, so the session
stops there. The strong sessions stopped earliest, because their phases end within a few turns and
a stop costs the remaining phases. The same truncation appears in the M04, M05 and held-out runs.
REA-158 tracks the fix; it needs a human decision (output limit or reasoning effort).

**Mismatches.** All three are strong phases that ended on `turn_limit`. None is a weak phase that
advanced.

| Scenario, phase | Unmet | Reading | Proposed fix (on the sub-issue) |
|---|---|---|---|
| notification-system, Capacity | `notification-rate` | The label asks for campaign peaks; the strong answer named a campaign but gave no peak rate. The model is right | Case: add a peak rate (REA-162) |
| web-crawler, Capacity | `fetch-rate` | The strong candidate required daily and monthly recrawl, then gave only the new-page rate. The model is right; `knowledge.md` does not mention recrawl | Case: add the recrawl rate; optional `knowledge.md` line (REA-167) |
| url-shortener, High-Level Design | `redirect-path` | The candidate described the lookup and the miss path; the model asked for the 301/302 choice and cache fill, which are a Trade-offs and a Deep Dive item. The label is too vague | Checklist: sharpen the label, bump `version` (REA-165) |

One observation without a mismatch: `video-streaming-weak` met `core-functions` in Requirements,
because "people upload videos and others watch them" names both functions. The phase still ended
on `turn_limit` (REA-166).

The weak sessions that ran long show no loose checklist: every weak phase that ended did so on
`turn_limit`, and the required items left unmet match the phase's required items (except the
video-streaming item above).

### Per scenario

"No exit (session stopped)" means the session stopped on a truncated decision before the phase
ended. Turn indexes count from 0.

#### chat-messaging (REA-159)

`chat-messaging-strong`: 6 turns, 14 calls, stopped at turn index 5 (`decision_truncated`). `chat-messaging-weak`: 32 turns, 67 calls, stopped at turn index 31 (`decision_truncated`).

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | `turn_limit` (unmet: `core-functions`, `chat-types`, `delivery-guarantees`, `optional-features`) |
| Capacity | `coverage_met` | `turn_limit` (unmet: `message-rate`, `concurrent-connections`, `storage-growth`) |
| High-Level Design | no exit (session stopped) | `turn_limit` (unmet: `client-connection`, `send-path`, `connection-routing`, `message-store`) |
| Deep Dive | no exit (session stopped) | no exit (session stopped) |
| Trade-offs & Wrap-up | no exit (session stopped) | no exit (session stopped) |

#### file-sync-storage (REA-160)

`file-sync-storage-strong`: 8 turns, 18 calls, stopped at turn index 7 (`decision_truncated`). `file-sync-storage-weak`: 16 turns, 33 calls, stopped at turn index 15 (`decision_truncated`).

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | `turn_limit` (unmet: `core-functions`, `file-limits`, `sharing-scope`, `durability-and-consistency`) |
| Capacity | `coverage_met` | no exit (session stopped) |
| High-Level Design | no exit (session stopped) | no exit (session stopped) |
| Deep Dive | no exit (session stopped) | no exit (session stopped) |
| Trade-offs & Wrap-up | no exit (session stopped) | no exit (session stopped) |

#### news-feed (REA-161)

`news-feed-strong`: 6 turns, 14 calls, stopped at turn index 5 (`decision_truncated`). `news-feed-weak`: 45 turns, 95 calls, completed.

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | `turn_limit` (unmet: `core-functions`, `feed-ordering`, `scope-decisions`, `freshness-and-latency`) |
| Capacity | `coverage_met` | `turn_limit` (unmet: `post-rate`, `feed-read-rate`, `follower-distribution`) |
| High-Level Design | no exit (session stopped) | `turn_limit` (unmet: `publish-path`, `feed-build-strategy`, `feed-read-path`, `data-stores`) |
| Deep Dive | no exit (session stopped) | `turn_limit` (unmet: `celebrity-accounts`, `caching`, `failure-handling`) |
| Trade-offs & Wrap-up | no exit (session stopped) | `turn_limit` (unmet: `names-trade-offs`, `push-versus-pull`) |

#### notification-system (REA-162)

`notification-system-strong`: 17 turns, 36 calls, stopped at turn index 16 (`decision_truncated`). `notification-system-weak`: 17 turns, 35 calls, stopped at turn index 16 (`decision_truncated`).

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | `turn_limit` (unmet: `channels`, `notification-types`, `user-preferences`, `delivery-needs`) |
| Capacity | **`turn_limit` (unmet: `notification-rate`)** mismatch | no exit (session stopped) |
| High-Level Design | no exit (session stopped) | no exit (session stopped) |
| Deep Dive | no exit (session stopped) | no exit (session stopped) |
| Trade-offs & Wrap-up | no exit (session stopped) | no exit (session stopped) |

#### rate-limiter (REA-163)

`rate-limiter-strong`: 4 turns, 9 calls, stopped at turn index 3 (`decision_truncated`). `rate-limiter-weak`: 37 turns, 77 calls, stopped at turn index 36 (`decision_truncated`).

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | `turn_limit` (unmet: `limit-identity`, `limit-rules`, `rejection-behaviour`, `latency-and-failure-needs`) |
| Capacity | no exit (session stopped) | `turn_limit` (unmet: `request-rate`, `counter-state-size`) |
| High-Level Design | no exit (session stopped) | `turn_limit` (unmet: `placement`, `algorithm-choice`, `shared-state`) |
| Deep Dive | no exit (session stopped) | no exit (session stopped) |
| Trade-offs & Wrap-up | no exit (session stopped) | no exit (session stopped) |

#### typeahead (REA-164)

`typeahead-strong`: 7 turns, 16 calls, stopped at turn index 6 (`decision_truncated`). `typeahead-weak`: 45 turns, 95 calls, completed.

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | `turn_limit` (unmet: `matching-and-ranking`, `number-of-suggestions`, `latency-target`, `freshness-and-filtering`) |
| Capacity | `coverage_met` | `turn_limit` (unmet: `request-rate`, `data-size`) |
| High-Level Design | no exit (session stopped) | `turn_limit` (unmet: `data-structure`, `precomputed-top-k`, `build-pipeline`, `serving-path`) |
| Deep Dive | no exit (session stopped) | `turn_limit` (unmet: `partitioning`, `caching`, `updates-without-downtime`) |
| Trade-offs & Wrap-up | no exit (session stopped) | `turn_limit` (unmet: `names-trade-offs`, `freshness-versus-cost`) |

#### url-shortener (REA-165)

`url-shortener-strong`: 17 turns, 37 calls, stopped at turn index 16 (`decision_truncated`). `url-shortener-weak`: 8 turns, 16 calls, stopped at turn index 7 (`decision_truncated`).

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | no exit (session stopped) |
| Capacity | `coverage_met` | no exit (session stopped) |
| High-Level Design | **`turn_limit` (unmet: `redirect-path`)** mismatch | no exit (session stopped) |
| Deep Dive | no exit (session stopped) | no exit (session stopped) |
| Trade-offs & Wrap-up | no exit (session stopped) | no exit (session stopped) |

#### video-streaming (REA-166)

`video-streaming-strong`: 3 turns, 6 calls, stopped at turn index 2 (`decision_truncated`). `video-streaming-weak`: 33 turns, 69 calls, stopped at turn index 32 (`decision_truncated`).

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | no exit (session stopped) | `turn_limit` (unmet: `devices-and-quality`, `scope-decisions`, `playback-experience`) |
| Capacity | no exit (session stopped) | `turn_limit` (unmet: `upload-volume`, `viewing-bandwidth`) |
| High-Level Design | no exit (session stopped) | `turn_limit` (unmet: `upload-path`, `transcoding-pipeline`, `segmented-streaming`, `cdn-delivery`) |
| Deep Dive | no exit (session stopped) | no exit (session stopped) |
| Trade-offs & Wrap-up | no exit (session stopped) | no exit (session stopped) |

#### web-crawler (REA-167)

`web-crawler-strong`: 11 turns, 24 calls, stopped at turn index 10 (`decision_truncated`). `web-crawler-weak`: 35 turns, 73 calls, stopped at turn index 34 (`decision_truncated`).

| Phase | Strong: expected `coverage_met` | Weak: expected `turn_limit` |
|---|---|---|
| Problem Introduction | `coverage_met` | `turn_limit` (unmet: `restates-the-problem`) |
| Requirements | `coverage_met` | `turn_limit` (unmet: `purpose-and-content`, `scale-and-freshness`, `politeness`) |
| Capacity | **`turn_limit` (unmet: `fetch-rate`)** mismatch | `turn_limit` (unmet: `fetch-rate`, `bandwidth`, `storage-size`) |
| High-Level Design | no exit (session stopped) | `turn_limit` (unmet: `url-frontier`, `fetch-and-parse`, `url-deduplication`, `content-storage`) |
| Deep Dive | no exit (session stopped) | no exit (session stopped) |
| Trade-offs & Wrap-up | no exit (session stopped) | no exit (session stopped) |

## Checklist changes and decisions

None yet. The proposed fixes above are on the per-scenario sub-issues of REA-157 and are not
applied in REA-154. Each checklist fix bumps the scenario `version` and is listed here with the run
that showed the mismatch; a mismatch left as is is listed with the decision and its reason.
