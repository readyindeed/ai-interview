# Interviewer knowledge: distributed rate limiter

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- What a limit is attached to: API key, user account, IP address, or a
  combination. IP addresses are shared behind NAT and easy to rotate, so they
  suit abuse protection more than billing plans.
- How limits are expressed: requests per second, per minute or per day; per
  endpoint or global; different values per plan.
- Hard or soft limits: is a small overshoot acceptable? Most public APIs
  tolerate a few percent.
- What a rejected client receives: HTTP 429 with a `Retry-After` header and,
  often, headers that show the remaining quota.
- Latency: the check sits on every request, so it should add about a
  millisecond, not tens of milliseconds.
- Failure behaviour: if the limiter breaks, should requests be allowed (fail
  open) or rejected (fail closed)?

## Capacity reasoning

- Example: 500,000 requests per second at peak means 500,000 limit checks per
  second. That load usually needs several counter store nodes.
- State: one counter per client per window. With 10 million active keys and
  about 100 bytes per counter, state is about 1 GB, which fits in memory.
- Sliding-window logs keep one timestamp per request, so their memory grows
  with the limit itself: a 1,000-per-minute limit means up to 1,000 entries
  per key.

## Counting algorithms

- **Fixed window counter.** One counter per client per window (for example per
  minute). Cheap and simple. A client can send twice the limit around a window
  boundary.
- **Sliding window log.** Stores the timestamp of every request and counts the
  ones inside the window. Exact, but memory grows with the limit.
- **Sliding window counter.** Combines the current and previous fixed windows,
  weighting the previous one by how much of it still overlaps. Close to exact
  with two counters.
- **Token bucket.** Tokens refill at a steady rate up to a maximum; each request
  takes one. Allows controlled bursts and needs two values per client (tokens
  and last refill time).
- **Leaky bucket.** Requests queue and leave at a fixed rate. Smooths traffic,
  but queued requests wait, which an API client may not expect.

## Shared state and correctness

- Counters must be shared, or each server enforces only its own share of the
  limit. An in-memory store with atomic increments is the common choice.
- "Read, then write" from two servers at once undercounts. Atomic operations
  (increment and read in one step, or a small server-side script) fix it.
- A network round trip per request adds latency. Batching, local counters that
  sync periodically, or a per-server share of the limit reduce it at the cost of
  accuracy.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Central in-memory counter store

API servers or a gateway call a shared in-memory store with atomic operations
for every request. Accurate and simple; the store must be replicated and
partitioned, and every request pays one network round trip.

### Local counters with periodic synchronisation

Each server counts locally and pushes its counts to a shared store every few
hundred milliseconds, pulling back the global totals. Very low latency; the
limit can be exceeded briefly by up to the traffic of one sync interval.

### Per-server limit shares

The limit is divided among servers (for example 1,000 per minute across 10
servers gives 100 each), and the load balancer spreads each client's requests
evenly, for example round robin. No shared store at all; uneven routing or a
changing number of servers makes limits inaccurate.

## Common mistakes

- Choosing an algorithm before deciding what the limit is attached to.
- Counters held in each server's memory with no sharing, so the real limit is
  the configured limit times the number of servers.
- Read-modify-write without atomicity, which lets bursts through.
- No answer to what happens when the counter store is unavailable.
- Making the check so expensive that rejected traffic still overloads the
  service.
