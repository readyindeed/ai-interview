<!-- REFDESIGN-CANARY-422d11b0619f817d -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: notification system

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- Push, email and text messages; in-app notifications out of scope.
- 500 million notifications per day; campaigns of up to 80 million.
- Urgent messages within 10 seconds; bulk within 6 hours.

## Components

1. **Intake API** validates the request (recipient, template, category,
   priority), stores a notification record with the caller's idempotency key,
   and enqueues it. A repeated key returns the existing record.
2. **Preference service** holds per-user opt-outs by channel and category, plus
   contact details, cached in memory.
3. **Queues** per channel and priority: urgent and bulk lanes for each channel.
4. **Channel workers** check preferences, render the template, call the
   provider with a timeout, and record the outcome.
5. **Provider adapters** with per-provider rate budgets, retries with
   exponential backoff, a circuit breaker and a secondary provider for email
   and text messages.
6. **Status store** keeps delivery status for 90 days; provider callbacks update
   it, and repeated bounces disable the contact.

## Key decisions

- **Separate urgent and bulk lanes** so campaigns never delay login codes.
- **At-least-once sending** with idempotency keys at intake and provider
  message IDs to limit duplicates.
- **Campaigns are throttled** to the provider budget and spread over hours.

## Failure handling

- Provider outage: the circuit opens, urgent traffic fails over to the second
  provider, bulk traffic waits in its queue.
- Worker crash: unacknowledged queue messages are redelivered to another worker.
