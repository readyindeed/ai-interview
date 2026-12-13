<!-- REFDESIGN-CANARY-13e5b828d60263e7 -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: distributed rate limiter

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- Limits are per API key, per minute, with values that depend on the plan.
- 500,000 requests per second at peak, about 10 million active keys.
- A few percent of overshoot is acceptable; added latency under 2 ms.

## Components

1. **API gateway** in front of the API servers runs the limit check before a
   request reaches application code.
2. **Rules service** stores plans and limits in a database; gateways cache the
   rules and refresh them every minute.
3. **Counter store:** an in-memory key-value store, partitioned by API key and
   replicated once. Each check runs one atomic script that implements a
   sliding window counter: it increments the current window and reads the
   previous one.
4. **Responses:** allowed requests carry `X-RateLimit-Remaining`; rejected ones
   get HTTP 429 with `Retry-After`.

## Key decisions

- **Sliding window counter**: close to exact, two counters per key, and
  bursts at window boundaries are much smaller than with a fixed window.
- **Atomic server-side script** prevents races between gateways.
- **Gateway placement** keeps rejected traffic away from application servers.

## Failure handling

- Counter store timeout (5 ms): the gateway fails open for most plans and
  applies a conservative local limit per gateway, so an outage degrades
  accuracy, not availability.
- Hot key: a gateway that sees a key far over its limit caches a "blocked until"
  decision locally for one second, so the store is not hit by every rejected
  request.
