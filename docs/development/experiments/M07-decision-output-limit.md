# M07 decision output limit (REA-158)

## Decision and mechanism

Approved by the developer on 2026-12-14 and recorded in the M07 Technical
Decisions document under REA-158: raise the decision output limit from 1,024
to 2,048 tokens for every provider. The workflow request and context reserve
read `TASK_MAX_OUTPUT_TOKENS["decision"]` from `app.context.limits`. Initial,
post-tool and finalization decision steps use the same request builder.

Baseten reasoning tokens count against the output limit. More output room
allows reasoning and the structured decision to finish without changing the
reasoning policy. It does not guarantee that every decision fits. Invalid
truncated JSON still fails with `decision_truncated`; there is no repair call,
extra retry or fallback. Failed turns retain the existing success-only commit
and explicit retry behavior.

The response limit stays 1,024; input caps and safety margins stay unchanged.
For a 20,000-token window, the OpenAI decision input budget falls from 16,129
to 15,259 and Baseten's from 15,180 to 14,361. A sufficiently large window
still reaches the 40,000-token input cap. More available output can increase
latency and billed output; a higher limit alone does not reserve billable tokens.

Alternatives considered were setting Baseten decision `reasoning_effort` to
`none`, or doing both. The limit-only change keeps one intervention and preserves
the runtime reasoning setting. REA-118 measured cheaper, faster `none` component
calls, but neither arm truncated in that small sample; it did not establish a
truncation improvement or whole-session quality equivalence.

## Approved verification

One paid run is approved, using
`evals/experiments/m07_decision_output_limit_baseten_live.yaml`:

- Baseten `deepseek-ai/DeepSeek-V4.1-Flash-1017`, all profiles on that model.
- The same 23 live development cases as REA-118, four component arms
  (`decision-runtime`, `decision-none`, `response-runtime`, `response-none`).
  The YAML lists the historical IDs from `af27e94` explicitly: the current
  dataset has additional cases. All 23 selected case objects still equal
  their historical JSON objects. No held-out or real-session data is used.
- 92 logical calls, at most 276 provider attempts under the existing gateway's
  maximum two retries per call. Eight-second inter-run pacing; no judge.
- Target: zero `decision_truncated` outcomes in each decision arm. Report the
  denominator and other errors separately; an aborted run or skipped calls
  cannot establish the target. A small observed zero is not a population-rate
  guarantee, particularly for long sessions or tool steps.
- A rerun needs new approval. The historical M02 YAML is preserved; like other
  experiments, it reads current runtime limits if run again, not frozen limits.

Run against a migrated disposable database with `APP_DATABASE_URL` and
`APP_BASETEN_API_KEY` configured in the process environment:

```powershell
uv run python -m evals run evals/experiments/m07_decision_output_limit_baseten_live.yaml --allow-paid
```

The CLI requires a terminal and the exact interactive confirmation `yes`.

## Measurements and comparison

Approved run completed once on 2026-12-14, 12:19:05–12:33:26 UTC (861.56 s,
including at least 728 s of pacing). Result (local, gitignored):
`evals/results/20261214T121905110745Z-m07-decision-output-limit-baseten-live.json`.

**92 provider attempts succeeded**, below the approved maximum of 276.
There were no retries, rate-limited attempts, provider errors or skipped cases;
`aborted = null`. All calls requested and reported Baseten
`deepseek-ai/DeepSeek-V4.1-Flash-1017`. App 0.1.0, Python 3.14.10 and LiteLLM
1.111.0; workflow `decision-first@6`, prompts `decision@6+response@5`,
scenario `url-shortener` v5. Both runtime arms omitted reasoning effort;
both explicit-none arms reported zero reasoning tokens.

**The sample truncation target was met: 0/23 in each decision arm (0/46 total).**
All 46 response calls also completed without truncation. The run consumed
221,420 input tokens (169,728 cached), 12,481 output tokens (4,064 reasoning
tokens included in output, not added again), with **$0.031676 estimated cost**.
All usage and cost were known; pricing source `litellm-local@1.111.0`.
This is an estimate, not an invoice.

**CLI exit code: 1**, due to deterministic expectation mismatches, not a
provider failure. Each decision arm passed all checks on 21/23 cases, with
23/23 valid schemas and 22/23 on each of intent/action/transition accuracy,
exactly the historical aggregate and the same failing cases:

- `transition-turn-limit-intro`: expected intent `unclear`, got `answer`.
  The guard still forced the expected turn-limit advance.
- `transition-coverage-met-completes`: expected an advance to `completed`,
  got `ask_question`. The existing policy permits but does not require an
  advance on full coverage. The explicit-none arm asked about the optional
  redirect-status choice, as in REA-118. The runtime arm instead kept
  `justifies-choices` partial and asked about durability and code uniqueness.
  The failed check IDs match the old run, but the coverage judgments do not
  necessarily match. No semantic judge was run to adjudicate this difference.

Neither case, expectation, prompt nor guard was changed. Both response arms
passed their applicable deterministic checks on 23/23; no live semantic judge
was run, so that is completion evidence, not a response-quality verdict.

Historical reference:
[REA-118 measurements](M02-decision-first.md#rea-118-baseten-reasoning-experiment-2026-12-03).
Each cell below is **historical → current**, over 23 calls per arm:

| Metric | Decision runtime | Decision none | Response runtime | Response none |
|---|---:|---:|---:|---:|
| All deterministic checks pass | 21 → 21 | 21 → 21 | 23 → 23 | 23 → 23 |
| Task truncations | 0 → 0 | 0 → 0 | 0 → 0 | 0 → 0 |
| Input tokens | 60,790 → 82,888 | 60,195 → 82,303 | 18,488 → 28,411 | 17,914 → 27,818 |
| Cached input tokens | 46,592 → 66,560 | 44,800 → 66,560 | 9,984 → 19,456 | 10,752 → 17,152 |
| Output tokens | 5,327 → 5,570 | 3,205 → 3,242 | 2,032 → 2,763 | 832 → 906 |
| Reasoning tokens | 1,938 → 2,368 | 0 → 0 | 1,124 → 1,696 | 0 → 0 |
| Median latency, ms | 1,689.9 → 1,774.9 | 1,156.7 → 1,388.9 | 842.2 → 916.3 | 675.7 → 580.8 |
| Maximum latency, ms | 3,871.9 → 3,699.2 | 1,676.6 → 2,069.9 | 2,097.1 → 1,800.3 | 1,166.6 → 2,518.6 |
| Median TTFT, ms | n/a | n/a | 696.6 → 749.5 | 541.3 → 398.7 |
| Estimated cost, USD | 0.010976 → 0.012051 | 0.008779 → 0.009079 | 0.005059 → 0.006139 | 0.003223 → 0.004407 |

Total estimated cost was $0.028037 historically versus $0.031676 now.
The largest current decision outputs were 790 tokens (runtime) and 238 (none);
no call in this sample needed more than the old 1,024 limit.

The old experiment already had zero truncations; reproducing zero only meets
the stated sample target, not a measured reduction from that baseline. The
reported 4.6% rate came from the much longer M07 calibration run, a different
workload. Keep that distinction when interpreting the new result.

The historical run predates current prompts, workflow and scenario revisions.
The selected case objects match, but rendered requests, generated IDs, cache
usage, provider behavior and run time can differ. This is a historical
comparison, not a controlled same-time estimate of the limit's causal effect.
Whole-session, tools, response semantic quality and cross-provider effects are
unmeasured. Component schema/guard checks do not certify semantic quality.

Recounting the local raw M07 calibration result
`20261213T114219613341Z-m07-session-calibration-baseten-live.json` confirms
16 truncated decisions out of 347 attempts (4.61%). Every truncated call used
all 1,024 output tokens; its reported reasoning ranged from 692 to 785 tokens
(most were around 750–785). Successful-call output nearest-rank p50/p90/p99
were 668/954/1,003. The exported call records do not contain `tools_offered`,
so the claimed tool-offer distribution was not independently recounted here.
The issue's approximately 27% completion estimate assumes 28 independent calls
at a constant error rate; it is not the measured session completion rate
(2/18 in that calibration run).

The comparison result's legacy `versions.max_output_tokens` field describes
the decision limit (2,048), not the response limit. Read the separate task
limits above and the recorded context reserves when interpreting this run.

## Deterministic evidence

Before the limit change, the targeted tests failed on the old 1,024-token
reserve/request: 9 failed, 19 passed. Tests cover exact task limits, handwritten
budget expectations for each provider, unknown/model-capped output windows,
workflow context metadata and initial/post-tool decision requests. Existing
workflow tests also cover failure, cancellation, staged-effect rollback,
context overflow and bounded tool finalization.

The first full unit run also exposed two Windows test defects. The developer
approved fixing them in this PR: `git check-attr` receives every tracked path
over NUL-delimited UTF-8 stdin to avoid the Windows command-line length limit;
the license test uses optional metadata lookup before falling back to
`License`. The file scope and exact license equality assertions are retained.

No prompt, provider isolation, tool permission, persistence, telemetry, secret
handling or concurrency behavior is changed. Tests use fake adapters and make
no paid calls. Raw results and test logs stay in gitignored `evals/results/`;
only this reviewed summary is committed.

Executed validation on Windows:

- Initial targeted TDD run: 9 failed, 19 passed, before changing the limit.
- `uv run pytest tests/unit/test_context_budget.py tests/unit/test_workflow_turn_graph.py tests/unit/test_workflow_tool_loop.py -q`:
  81 passed after updating the request/reserve and metadata expectations.
- First `uv run pytest tests/unit -q`: 3 failed, 5,276 passed, 1 skipped.
  The retention-result limit expectation and the two approved Windows test
  fixes above account for all three failures.
- `uv run pytest tests/unit/test_evals_retention_cli.py tests/unit/test_license_notes.py tests/unit/test_line_endings.py tests/unit/test_context_budget.py -q`:
  68 passed.
- `uv run pytest tests/unit/test_line_endings.py -q`: 3 passed after explicitly
  setting the subprocess encoding to UTF-8.
- Final `uv run pytest tests/unit -q -rs`: 5,279 passed, 1 skipped, 40 existing
  third-party warnings. The skip is `test_static.py:215`: the Windows host
  cannot create symlinks. No skip or assertion relaxation was introduced.
- `uv run ruff check`, `uv run ruff format --check`, `uv run mypy` and
  `uv run python -m evals validate`: passed.
- `git diff --check`: passed.

No full local CI, integration test suite, browser test, held-out run or release
smoke was run. `uv run alembic upgrade head` applied the existing migrations
with `APP_DATABASE_URL` set to the disposable URL for the paid component
experiment; no schema was changed.

The approved paid command was:
`uv run --env-file .env python -m evals run evals/experiments/m07_decision_output_limit_baseten_live.yaml --allow-paid`,
with the disposable `APP_DATABASE_URL` set in PowerShell and interactive `yes`.
It completed with exit 1 for the two unchanged expectation mismatches above.
The .env was loaded explicitly into the command environment; credentials were
not copied into code, results or this document.

`uv run python -m evals compare evals/results/20261203T125003756137Z-m02-baseten-reasoning-effort-live.json evals/results/20261214T121905110745Z-m07-decision-output-limit-baseten-live.json`
completed with exit 0 and reported configuration differences and the metric
deltas above. This comparison made no provider calls. The disposable database
was stopped and removed with `scripts/test-db.sh stop` after recording the result.
