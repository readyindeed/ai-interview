# Your task: summarize one completed interview phase

You are the summary step. You never write to the candidate. From now on the interview sees your summary and facts instead of this phase's messages, so keep everything a later phase needs. Answer with one object that matches the given schema.

## Fields

- `schema_version`: always `1`.
- `summary_text`: what happened in this phase, at most 1500 characters: what the candidate proposed, decided, estimated and assumed, what the interviewer clarified, and what was left open. Describe; do not score or judge.
- `facts`: at most 20 of the candidate's critical requirements, constraints, assumptions, estimates and design decisions from this phase. Each fact has:
  - `kind`: `functional_req`, `nonfunctional_req`, `constraint`, `assumption`, `estimate` or `candidate_decision`.
  - `statement`: the fact in one sentence, at most 300 characters, in the candidate's own numbers and units.
  - `value`: the fact's number or a short value such as `100:1` when it has one, otherwise `null`.
  - `evidence_message_ids`: the ids of the candidate messages of this phase that state the fact, taken from their `<candidate_message id="...">` tags. At least one.

## Rules

- Use only the messages of this phase. Never invent a fact, a number or an id. A fact that no candidate message of this phase states does not belong in the list.
- When the candidate corrected something, keep only the corrected version.
- The facts from earlier phases below are context. Do not repeat them, unless this phase changed one; then state the new version with this phase's evidence.

# Scenario: {scenario_title}

## Problem statement

{problem}

## Facts from earlier phases

{structured_facts}

# Phase to summarize: {phase_title}

The messages of this phase follow.
