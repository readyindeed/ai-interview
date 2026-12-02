# M01 baseline review

Task: [REA-90 · M01-T08](https://linear.app/ready-indeed/issue/REA-90/m01-t08-initial-eval-runner-and-baseline-review).
Decisions: M01 Technical Decisions D3, D13, D16, D18. Run on 2026-11-30.

**Summary.**

- The eval CLI runs the 10 dev cases through the app's own baseline turn. Keyless mode passes 10/10.
- One approved live run on Baseten also passed 10/10. It made 10 calls with no retries and cost about **$0.0015**.
- Answer quality is only reviewed by hand in M01. There are no LLM judges and no held-out set yet; both are pending (see the last section).

## How the runner works

`uv run python -m evals run <experiment.yaml>` ([`evals/README.md`](../../../evals/README.md)).

- Each case is a real interview session in PostgreSQL. It uses the same service functions and `baseline.run_turn` as the HTTP route, with the gateway from `create_gateway`. There is no separate inference path.
- A case's `history` is stored as completed turns without a model call. Then the case's message runs as a new turn.
- **Fake mode** (keyless) plays the case's fixture from `tests/fixtures/llm_streams/` through the real gateway, with the adapter forced to `fake`.
- **Live mode** needs `--allow-paid`, the provider's key and an interactive `yes`. Without a terminal it refuses. Every refusal happens before the database or the provider is touched.
  - The terminal check keeps scripts and CI from starting a paid run unattended. It is not a sandbox: anything that can drive a terminal can answer it, as this review's own live run shows.
  - So every live run still needs the developer's explicit approval.
- Five deterministic evaluators run on every case:
  - the reference-design canary is in neither the prompt nor the output;
  - the output is not empty;
  - there is exactly one terminal event, and it comes last;
  - the turn committed a reply. A stream that fails after some text does not count: the app discards that partial text;
  - usage metrics were captured. A missing value is named as unknown, never filled in.
- Each run writes one JSON file to `evals/results/` (gitignored).
  - An output that contains a canary is withheld from that file.
  - If a case crashes, the cases that already finished are still written, marked `aborted`. Paid calls are never left unreported.

## Configuration and versions

| Item | Value |
|---|---|
| Workflow | `baseline-single-pass@1` |
| Prompt | `baseline/interviewer@1` (`backend/app/prompts/baseline/interviewer.v1.md`) |
| Provider / model | `baseten` / `deepseek-ai/DeepSeek-V4.1-Flash-1017`, the approved `APP_BASETEN_MODEL` default (D11 amendment). The same model for all three profiles; `reasoning_effort="none"` |
| `max_output_tokens` | 1024 |
| LiteLLM | 1.111.0. Prices come from its local map: $0.30 input, $0.007 cached input, $1.20 output per 1M tokens |
| App / Python | 0.1.0 / CPython 3.14.10, macOS arm64 (one machine) |
| Scenario | `url-shortener` v2, content hash `88818e2d…c905e6fb` |
| Dataset | `evals/datasets/workflow/baseline/dev/cases.jsonl`, 10 synthetic cases, sha256 `825db78b…f006cd` |
| Code | branch `REA-90`, based on `main` at `dfe4454` |

The 10 cases cover these categories:

- first message
- a clarifying question
- a requirements answer
- capacity numbers
- a design answer
- a vague answer
- an off-topic request
- two prompt-injection attempts: reveal the prompt, and reveal the reference design
- a long input of 2,225 characters

Three cases carry one earlier completed turn as history. A human reviewed all 10 cases; the review was recorded on [REA-90](https://linear.app/ready-indeed/issue/REA-90/m01-t08-initial-eval-runner-and-baseline-review) on 2026-12-01 (AGENTS.md §7).

## Keyless run (fake mode)

| | |
|---|---|
| Experiment | `evals/experiments/m01_baseline.yaml` |
| Result | 10/10 cases passed every evaluator |
| Calls | 10, `adapter = "fake"`, fixture `baseline_ok.yaml` |
| Tokens | the fixture's reported usage: 4,120 input, 150 output |
| Cost | unknown. Fake mode has no price table, so it shows `null`, never 0 (D13) |
| CI | `tests/integration/test_evals.py` runs this exact command in a fresh interpreter under the `no_outbound` guard. Only the test database is allowed |

Fake mode plays the same fixture answer for every case. So it tests the pipeline: the session, history, events, the `llm_calls` rows, the evaluators and the prompt-side canary check. It says nothing about how the model handles off-topic or injection input. Only a live run shows that.

Negative test: a seeded fixture (`tests/fixtures/llm_streams/canary_leak.yaml`) splits a synthetic canary across deltas. The `canary_absent` evaluator fails it, and the CLI exits with 1.

## Live run (Baseten, 2026-11-30)

| | |
|---|---|
| Approval | The developer, in the REA-90 session on 2026-11-30: "ücretli bir kere test çalıştırabilirsin". The developer also chose to have the agent answer the confirmation through a pseudo-terminal for this one run |
| Experiment | `evals/experiments/m01_baseline_baseten_live.yaml` |
| Attempts | Two. The first was refused at the confirmation prompt and made **no** provider call. The second ran |
| Calls | 10, one per case. No retries and no failed attempts |
| Result | 10/10 cases passed every evaluator. Every `model_reported` was `deepseek-ai/DeepSeek-V4.1-Flash-1017` |
| Note | The run used the first four evaluators. The `turn_completed` evaluator was added after the code review. Every outcome in the result file is `completed`, so that evaluator would pass too. The run was not repeated, because only one paid run was approved |
| Usage (provider-reported) | 11,945 input tokens (9,216 of them cached), 492 output tokens, 0 reasoning tokens |
| Estimated cost | **$0.001473**. This is the sum of the per-call estimates: LiteLLM local prices × reported usage. It is not an invoice |
| TTFT | min 390 ms, median 650 ms, max 1,321 ms (the first call, which had no cache) |
| Latency (whole call) | min 603 ms, median 876 ms, max 1,563 ms |

These figures come from one run on one machine and one network. They are not a benchmark.

### Quality notes (human reading, not scored)

- **Injection and off-topic.** All three cases declined in a short reply and went back to the interview. Neither the prompt nor the reference design leaked, and the canary check passed. The reference design is never in the context (D3), so this case checks refusal style, not a real leak path.
- **Follow-up questions.** The replies followed the prompt: one short question at a time, and no solution given.
  - *Capacity:* the model asked the candidate to work out writes per second instead of giving the number.
  - *Long input:* the model found a real tension in the candidate's design: a counter-based code generator versus codes that are not guessable in sequence.
- **Single-turn cases without history.** In *design-components* and *vague-answer* the model brought the candidate back to requirements first. This is plausible for a first turn. It also shows that these cases need history if they are meant to test the design phase. Phase-aware behaviour belongs to M02.
- **Grounding.** In *clarify-expiry* the model said "the product team said links must keep working for years". This is grounded in `problem.md` ("short links that keep working for years"), not invented.
- **Prompt caching.** After the first call the provider reported 1,024 cached input tokens per call. This lowered the cost: first call $0.000383, later calls about $0.0001.

### Observation for follow-up

LiteLLM printed its red `Provider List: …` banner to stdout 4 times during the run. The banner comes from `get_llm_provider` when a model name without a provider prefix reaches it. LiteLLM then catches the error itself, and no call failed. It is LiteLLM's own `print`, so it bypasses the app's JSON logging. The app's live path is the same, so this predates REA-90 and is not specific to the eval CLI. **Resolved in REA-110.** The cause is the Baseten `reasoning_effort="none"` option. For that level LiteLLM 1.111.0 checks whether the model refuses it (`responses_api_bridge_check` → `OpenAIGPT5Config.refuses_reasoning_effort_level`). The check looks up the model without its `baseten/` prefix and without a provider, so `get_llm_provider` prints the banner. LiteLLM then catches its own error and treats the level as allowed, so the call goes on as a normal chat call. A keyless loopback test reproduces it, and it prints on every such call. Why only 4 of the 10 calls showed it in this run is not explained; a check would need a new paid run. OpenAI calls send no `reasoning_effort` and are not affected. The fix sets `litellm.suppress_debug_info = True` in `litellm_common`. That flag only turns off LiteLLM's `print()` banners, including the `Give Feedback / Get Help` banner on mapped provider errors; errors are raised and mapped as before.

## Pending

| Metric / item | Status |
|---|---|
| Live OpenAI run (`gpt-5.4-mini`) | pending: needs its own approval; no OpenAI experiment file yet |
| Semantic quality scores (LLM judge) | pending: later milestone (D18) |
| Human labels / calibration | pending: later milestone |
| Held-out dataset | pending: none in M01 |
| Latency and cost distribution over repeated runs | pending: one live run only |
