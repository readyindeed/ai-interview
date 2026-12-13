---
schema_version: 1
id: rate-limiter
scenario_id: rate-limiter
version: 1
title: "Lesson: counting requests across many servers"
---

# Counting requests across many servers

A rate limiter answers one question for every request: may this client send
another request right now? The question is easy on one machine. It becomes
interesting when many servers must agree, when the answer must take about a
millisecond, and when the part that keeps the counts can fail.

## What to take from this lesson

- How to decide what a limit belongs to and what a rejected client sees.
- Five counting algorithms and the weakness of each.
- Why shared counters need atomic updates.
- What "fail open" and "fail closed" mean, and how to choose.

## 1. Decide what you are limiting

A limit is attached to something you can read from a request:

- an **API key** fits paid plans with different limits;
- a **user account** fits apps where people log in;
- an **IP address** fits abuse protection, but many people can share one
  address, and one attacker can use many.

Then decide the unit (per second, per minute, per day), whether limits differ
by plan or endpoint, and what a rejected client receives. A common answer is
HTTP status 429 with a `Retry-After` header.

## 2. Estimate the load on the limiter itself

The limiter checks every request, so its load equals the API's load. If the API
peaks at 500,000 requests per second, the limiter answers 500,000 questions per
second. The state is usually small: 10 million clients with about 100 bytes
each is about 1 GB, which fits in memory.

## 3. Pick a counting algorithm

| Algorithm | Keeps per client | Weakness |
|---|---|---|
| Fixed window | One counter per window | Up to twice the limit around a window boundary |
| Sliding window log | A timestamp per request | Memory grows with the limit |
| Sliding window counter | Two counters | Slightly approximate |
| Token bucket | Token count and last refill time | Bursts up to the bucket size are allowed by design |
| Leaky bucket | A queue | Requests wait instead of being rejected |

There is no single best choice. Say which behaviour your requirements need.

## 4. Share the counts

If each server keeps its own counters, a client spread over 10 servers gets ten
times its limit. The common fix is a shared in-memory store. Two servers that
read a counter, add one and write it back at the same moment lose one of the
updates. Use an operation that increments and reads in one atomic step.

A network call per request costs time. Two cheaper options trade accuracy for
speed: count locally and synchronise every few hundred milliseconds, or give
each server a fixed share of the limit.

## 5. Plan for failure

When the counter store does not answer, the limiter must still decide:

- **fail open:** allow requests, keeping the API available but unprotected;
- **fail closed:** reject requests, protecting the backend but causing an
  outage for every client.

Many systems fail open with a conservative local limit and a short timeout, so a
store problem never adds seconds to every request.

## 6. Mistakes to avoid

- Counters only in each server's memory.
- Read, add, write without atomicity.
- No plan for a slow or missing counter store.
- A rejection path so expensive that rejected traffic still causes overload.

## Practise

Start the rate limiter scenario and try to cover, in order: what a limit is
attached to, the number of checks per second, your algorithm and where counters
live, and what happens when the store fails.
