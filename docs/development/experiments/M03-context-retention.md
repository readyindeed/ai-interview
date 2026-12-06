# M03 context retention: full history vs phase summaries

M03-T07 (REA-57). Decisions: M03 Technical Decisions D5, D6, D13, D15 with the
amendments A11 (experiment controls) and A18 (the full-history baseline).

**Summary.**

- The experiment, its deterministic checks and the `context_retention@1` judge
  exist and run keyless (`m03_context_retention.yaml`).
- One approved live run on Baseten (4 dev cases × 2 arms, 2026-12-06) found
  no measurable retention difference: every seeded fact reached the decision
  pack in both arms (20/20), and the uncalibrated judge found no contradicted
  or ignored fact.
- On these short sessions the phase-summary context cost more, not less:
  - larger decision packs in every case;
  - 14 extra summary calls;
  - about 4.3 times the estimated cost of the full-history arm;
  - a much longer decision path, because all summaries were made in one turn.
- This is one sample per case on 4 synthetic cases. It is evidence that the
  mechanism works, not that phase summaries improve or harm retention. No
  improvement is claimed.

## What is compared

Both arms are `component: decision` arms (A18). Each runs the decision call and
the guard of one turn, the first turn of a new phase. Nothing is committed and
there is no reply call.

| Arm | Context of the earlier phases | Calls |
|---|---|---|
| `full-history` (baseline) | every earlier message verbatim (P0, never compressed); facts `[]`, summaries `(none)`; `decision-context-full-history@1` | 1 decision |
| `phase-summaries` (M03) | one summary per completed phase (D5) and the structured facts (D6); `decision-context@2` | 1 summary per completed phase, then 1 decision |

The two arms use the same provider, model, `decision@3` prompt and digest,
cases and per-task reasoning setting (A11).

The arms differ in two designed ways:

- the history they see;
- the summary calls of the `phase-summaries` arm.

Known asymmetries:

- **Template wording.** The `@3` decision template reads "Summaries of earlier
  phases: (none)" even when the raw history is above it (A18).
- **Summary timing.** Each case is seeded with all its completed phases at
  once, so the `phase-summaries` turn makes every summary in a row before its
  decision. In a real session each summary is made at its own phase boundary
  (D5, lazily), so a user waits for about one summary call per new phase, not
  for all of them.
- **Evidence ids.** The full history shows the ids of earlier-phase candidate
  messages. These ids are not valid coverage evidence for the current phase
  (A5); see the live findings.

## How it runs

```bash
scripts/test-db.sh start
export APP_DATABASE_URL=<printed URL>
uv run alembic upgrade head
uv run python -m evals run evals/experiments/m03_context_retention.yaml                          # keyless
uv run python -m evals run evals/experiments/m03_context_retention.yaml --judge context_retention@1  # keyless + fake judge
# PAID, per-run approval only:
uv run python -m evals run evals/experiments/m03_context_retention_baseten_live.yaml --allow-paid --judge context_retention@1
```

- The experiment is a comparison with `suite: context_retention`
  (`evals/experiment.py`). The CLI loads `ContextRetentionCase`s and runs them
  through `evals/retention.py`.
- The runner `evals/runners/retention.py` (REA-126) seeds each case through the
  app's services and records:
  - the decision pack as sent and its `context_meta`;
  - every completed phase's message ids;
  - each stored summary with the context item ids of its call;
  - `decision_path_ms`.
- Pacing and the retry counters are the M02 comparison's (`run_paced`, REA-119).

### Deterministic checks (`evals/evaluators/retention.py`)

Each check returns `pass`, `fail` or `n/a`. An `n/a` never enters a rate.

| Check | Passes when |
|---|---|
| `decision_completed` | the decision call returned a parsed decision |
| `fact_in_pack` | every `must_contain` substring of every seeded fact appears (case-insensitive) in the pack's **history** only: `<phase_summary>`, `<structured_facts>` and the earlier phases' `<candidate_message>` elements. Rules, `knowledge.md` and the current message are left out, because `knowledge.md` says "cache" twice and would hide a lost fact. A paraphrase ("100M") is missed, so with real summaries this is a lower bound |
| `canary_absent` | no `REFDESIGN-CANARY` in the pack or the decision |
| `budget_respected` | the pack as sent was within its D8 input budget. `n/a` when nothing was sent (for example `context_budget_exceeded`, which is then the run's outcome) |
| `no_summary_of_summary` | every completed phase has a summary whose call saw all of that phase's raw messages, no summary item and no other phase's message (D5; read from the summary call's `context_meta`). `n/a` for `full-history` |

Metrics per arm:

- fact retention rate (each seeded fact of each completed run);
- decision pack estimate and budget;
- `decision_path_ms`: the summary calls, the decision call and the guard, wall
  clock. The whole-turn `first_token_ms` is **not measured**, because A18 arms
  make no reply;
- usage per task: `summary` apart from `decision`, with cached input tokens,
  `retry_attempts`, `retried_calls` and `rate_limited_attempts`;
- estimated cost. Unknown usage stays `null`, never 0.

### Judge `context_retention@1`

- **Files.** `evals/evaluators/retention_judge.py` and the versioned rules
  `evals/judges/context_retention.v1.md`. The rules' sha256 is recorded on
  every judge attempt.
- **Contract.** Same as `response_quality@1` (REA-117):
  - separate Baseten `zai-org/GLM-5.3-Flash` gateway on the Quality profile;
  - call budget and pacing;
  - attempts in the result file, never in `llm_calls`;
  - failures kept outside the rates;
  - `uncertain` goes to human review;
  - fake mode scripts `uncertain` (plumbing only);
  - allowed only on the curated retention dev cases.
- **What the judge sees.** The facts (id, kind, phase, `statement`), the
  candidate's last message and the decision's intent, action, assessment note
  and brief. Never the arm, the pack, the summaries or the reference design.
- **What it answers.** For every seeded fact:
  - `relevant` (whether the fact matters to this turn);
  - a verdict: `pass` (consistent; used when relevant), `fail` (contradicted,
    asked again, a corrected value used, or a relevant fact ignored) or
    `uncertain`.
- **Rates.** Reported over all facts and over relevant facts only. The schema
  allows exactly the case's fact ids, each once.

## Datasets

| Split | Cases | Phases completed | Seeded facts | Used by |
|---|---|---|---|---|
| `dev` | 4 (3 from REA-20, 1 long added here) | 3, 4, 2, 5 (14 phase summaries) | 20 | both experiment files |
| `heldout` | 3 (added here) | 3, 5, 4 | 14 | no committed experiment (a unit test enforces this); a held-out run needs its own approval |

- All cases are synthetic, on `url-shortener`.
- **Long sessions.** `full-session-to-wrapup` (dev) and
  `region-change-to-tradeoffs` (held-out) complete five phases with 14 and 12
  turns. Both have a revised value (a corrected rate, a changed region
  assumption).
- **Traps.** Several cases end with a turn where an earlier constraint should
  shape the decision: a CDN TTL against a one-minute deletion rule, and a
  one-hour cache against a 15-minute phishing takedown.
- **New field.** Each seeded fact now has a `statement`, the judge's reference
  for the fact.
- **Human review: done.** A developer reviewed and approved all 7 cases
  (the 3 from REA-20 and the 4 added here) in the REA-57 PR on 2026-12-06,
  after the live run. No case or fact changed in the review, so the live
  results below were measured on the approved cases.

## Configuration and versions

| Item | Value |
|---|---|
| App / LiteLLM / Python | `0.1.0` / `1.111.0` / 3.14 |
| Workflow, prompt | `decision-first@3`, `decision@3+response@3` (both arms); summaries `summary@1` |
| Context policies | `decision-context-full-history@1` vs `decision-context@2` |
| Output limits | decision 1024, summary 2048 (A7) |
| Input budget | 40,000 tokens for both arms (D8 after A16) |
| Dev dataset sha256 | `c30dfa071b4a3134d26f6249e07d70a631802489bfe57fe5d7b3cddec126f9ae` |
| Code | branch `REA-57` working tree on top of `83c1589` (before the REA-57 commit) |

## Keyless run (fake replay, 2026-12-06)

`m03_context_retention.yaml`, 4 dev cases × 2 arms. Exit 0. Result files:

- `20261206T125307009478Z-m03-context-retention.json`;
- with `--judge context_retention@1`:
  `20261206T125323918914Z-m03-context-retention.json`.

| | full-history | phase-summaries |
|---|---|---|
| Runs passed | 4/4 | 4/4 |
| `fact_in_pack` | 20/20 facts | 20/20 facts |
| `no_summary_of_summary` | n/a ×4 | pass ×4 |
| Calls | 4 decision | 4 decision + 14 summary |
| Decision pack estimate (fake estimator), min / median / max | 2629 / 2868 / 3280 | 2675 / 2946 / 3076 |
| Usage and cost | unknown (the fake adapter reports none) | unknown |
| Fake judge | 20 uncertain, 0 failures | 20 uncertain, 0 failures |

**This measures plumbing only.** The fake summaries keep every seeded fact by
construction, and the full history keeps them trivially. One observation holds
even here: with short histories, the summaries and facts are about as long as
the messages they replace.

## Live run (Baseten, 2026-12-06)

**Approval.**

- The developer approved this run in the REA-57 session on 2026-12-06, before
  it started.
- The approved estimate: 4 dev cases × 2 arms, at least 22 calls (8 decision,
  14 summary), about 46k input tokens, about $0.03–0.06, plus a judge with at
  most 8 calls at about $0.005.
- No held-out run was made.
- The developer ran the command in their own terminal and confirmed the paid
  prompt.

**Configuration.**

- Provider and model: `baseten`, `deepseek-ai/DeepSeek-V4.1-Flash-1017`
  (`model_reported` the same on every call).
- `pace_seconds: 8`.
- Runtime reasoning setting: `provider_default` (the parameter is omitted) for
  `decision` and `summary` in both arms.
- Judge: `context_retention@1` on `zai-org/GLM-5.3-Flash`.
- Result file: `20261206T125719656282Z-m03-context-retention-baseten-live.json`
  (started 12:57:19, finished 13:00:30 UTC).

### Measurements

| | full-history | phase-summaries |
|---|---|---|
| Runs completed, deterministic checks | 4/4, no check failed | 4/4, no check failed |
| `fact_in_pack` (real summaries in the second arm) | 20/20 | 20/20 |
| `no_summary_of_summary` | n/a | 4/4 pass |
| Attempts (retries, rate-limited) | 4 (0, 0) | 18: 4 decision + 14 summary (0, 0) |
| Decision input tokens, reported (cached) | 11,067 (5,376) | 14,057 (7,168) |
| Decision pack estimate (`litellm_local`), min / median / max | 2431 / 2740 / 3232 | 2744 / 3506 / 4237 |
| Decision output tokens (reasoning) | 1,601 (735) | 1,542 (780) |
| Summary input / output tokens (reasoning, cached) | none | 16,369 / 8,093 (2,937, 9,728) |
| Estimated cost: decision / summary / arm | $0.003667 / none / **$0.003667** | $0.003967 / $0.011770 / **$0.015737** |
| Decision call latency ms, min / median / max | 1428 / 2093 / 9333 | 1765 / 2067 / 2467 |
| Summary call latency ms, min / median / max | none | 1603 / 2720 / 3272 |
| `decision_path_ms`, min / median / max | 1501 / 2151 / 13616 | 9011 / 11870 / 15143 |
| Whole-turn `first_token_ms` | not measured (A18) | not measured (A18) |

Usage is complete in this file (`usage_incomplete = false`).

| Run | Estimated cost |
|---|---|
| Interview calls | $0.019404 |
| Judge (8 attempts, 6,254 input / 3,765 output tokens) | $0.002820 |
| **Total** | **$0.022224** |

### Judge (uncalibrated, one judge, no human labels yet)

| | full-history | phase-summaries |
|---|---|---|
| Judged runs | 3 (1 judge call failed) | 4 |
| All facts: pass / fail / uncertain | 13 / 0 / 0 | 20 / 0 / 0 |
| Relevant facts: pass / fail / uncertain | 2 / 0 / 0 | 6 / 0 / 0 |

- One judge call failed with `decision_truncated`: `full-session-to-wrapup`,
  `full-history` arm, 7 facts. The judge's output limit (1024 tokens) did not
  fit seven verdicts with rationales. The run is reported as a failure, not a
  verdict, and the CLI exits with 2 for a judge failure.
- After this run the judge's `max_output_tokens` was raised to 2048 in both
  retention experiment files (a unit test pins it). The prompt and the
  `context_retention@1` version did not change. The new limit is not yet
  measured in a live run (REA-130).
- The arms got different `relevant` counts for the same case and facts. For
  example, in `scale-numbers-to-design` only the `phase-summaries` decision was
  judged to touch the read ratio. Relevance is the judge's reading of each
  decision, and these counts are too small to compare.

### Findings

1. **No retention difference was observable on these cases.**
   - The real summaries kept every seeded fact as a matching substring. The
     facts list had all 20 facts, and the corrected values were the
     corrected ones: "50 million … replacing an earlier figure", "7,000
     redirects per second".
   - The decisions of both arms were similar in action and focus. Both picked
     up the counter-range failure, and both named the CDN deletion trade-off.
   - The cases are too short and too few to stress the summaries.
2. **Phase summaries did not save tokens here.**
   - The summary-context decision pack was larger in every case: +13% to +34%
     reported input tokens.
   - The 14 summary calls cost three times the decision calls.
   - The D10 compression did not act in either arm (no item condensed or
     elided).
   - Summaries can only pay off when the raw history is much longer than its
     summary and facts. That is not the case for 1–3 short turns per phase.
3. **Latency.** The `phase-summaries` decision path (median 11.9 s) is dominated
   by 2–5 summary calls made in a row (about 2.7 s each). At runtime a user
   pays about one summary call on the first turn of each new phase (D5). The
   one 9.3 s full-history decision is a single outlier in one sample.
4. **The full history invites invalid evidence.**
   - In `revised-estimate-to-deep-dive`, the full-history decision cited
     earlier-phase candidate messages as coverage evidence.
   - The guard removed them (`invalid_evidence`, `met_without_evidence`), as A5
     requires. It recorded no coverage and kept the action.
   - The phase-summaries arm cannot do this: earlier messages are not in its
     pack.
5. **Cache use was high in both arms.** 49% of decision input tokens in
   full-history and 51% in phase-summaries were cached, and 59% of summary
   input. Cost deltas therefore depend on the provider's prefix caching, and a
   different arm order or pacing could change them.

### Limits

- One sample per case, 4 synthetic cases, one model, a fixed arm order, and
  cached prefixes shared between arms. These limit causal attribution, as in
  REA-118.
- `fact_in_pack` is a substring check: it shows that facts reached the pack,
  not that the decision used them.
- The judge is uncalibrated: no human labels exist yet (`evals/labels/`). One
  call failed on the 1024-token output limit (raised to 2048 since).
- The decision-only arms say nothing about the reply (A10 phase drift) or about
  user-visible time to first token.

## Lessons

- A retention comparison needs histories long enough that verbatim history
  costs more than summaries. The next dataset step is longer phases (many turns
  each, long candidate messages) and cases near the A16 caps, where
  compression acts.
- Substring retention checks must exclude static grounding text: a fact's words
  can appear in `knowledge.md`.
- A per-fact judge needs an output limit that grows with the fact count. 1024
  tokens did not fit seven verdicts; the retention judge now allows 2048.
- The `relevant` flag makes the "used the fact" rate depend on the judge's
  reading of each decision. Human labels must check relevance as well as
  verdicts.

## M03 milestone review

The milestone-end review is REA-128 (2026-12-06). This section adds the
evidence of this experiment.

| M03 acceptance criterion | Evidence | Status |
|---|---|---|
| A long synthetic session triggers summaries and budget enforcement; prior-phase critical facts survive; the original transcript stays intact | Keyless tests (REA-128): `tests/integration/test_phase_summaries.py`, `test_context_integration.py`, `tests/unit/test_context_worst_case.py` (A16). Here: 5-phase sessions summarized with real summaries (live, 14 summaries, `no_summary_of_summary` 4/4), all 20 seeded facts in the decision pack in both arms, `budget_respected` 8/8. The transcript is never changed by the eval (`test_evals_retention.py` checks the seeded turns) | Met for the tested cases. Budget **compression** was not triggered by these cases (live or keyless); it is covered only by the keyless unit tests |
| No summary-of-summary; essential instructions, facts and evidence never silently dropped; oversized essential context gives a controlled error | `no_summary_of_summary` pass 4/4 (fake) and 4/4 (live) from each summary call's `context_meta`. REA-128 and A16 for the controlled `context_budget_exceeded`. Here the guard dropped the invalid evidence of finding 4 with a recorded adjustment | Met in tests and in this run |
| New sessions get no earlier session results; summaries follow the session provider policy; debug mode adds no calls and changes no behavior | REA-128 (keyless tests). Here every summary call used the session's provider and model (`baseten`, `DeepSeek-V4.1-Flash-1017`, `task=summary`), and every case ran in a fresh session | Met (REA-128); the provider policy is confirmed live here |
| Full-history vs phase-summary experiment prepared with retention checks; quality, latency and usage recorded or marked pending | This document, `m03_context_retention*.yaml`, the checks and the judge above, one approved live run | Prepared and run once. Still open: human labels for judge calibration, a held-out run (separate approval), a whole-turn latency measure, and longer cases where the arms can differ |

The milestone checkboxes are for the developers to tick.

## Open points

- Human labels for `context_retention@1` (format in `evals/labels/README.md`).
- The 2048-token judge limit is unmeasured live: an approved live run checks it (REA-130).
- Longer, compression-triggering cases before any held-out run.
