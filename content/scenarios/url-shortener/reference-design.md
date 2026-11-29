<!-- REFDESIGN-CANARY-9694c7508e739cf0 -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: URL shortener

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- 10 million new links per day, 100:1 read/write ratio.
- Links do not expire by default; optional expiry per link.
- Basic click counts, not full analytics.

## Components

1. **Load balancer** in front of stateless API servers.
2. **API servers** handle `POST /links` (create) and `GET /{code}` (redirect).
3. **ID allocator:** each API server leases a block of 10,000 IDs from a
   coordination store and encodes each ID in base62 with a 7-character
   minimum. No per-request coordination; a server crash wastes at most one
   block of IDs.
4. **Primary store:** a key-value table `code -> {long_url, created_at,
   expires_at}`, partitioned by a hash of the code and replicated three times.
5. **Cache:** an in-memory cache with LRU eviction on the redirect path. Most
   redirects are served from it.
6. **Click events:** the redirect handler sends an event to a log/queue
   asynchronously; a consumer aggregates counts. A slow analytics pipeline never
   slows a redirect.

## Key decisions

- **302 redirects**, so every click reaches the service and is counted. 301
  would reduce load but hide repeat visits.
- **Block-leased counters** instead of random codes: no collision checks, at
  the cost of guessable sequences. If guessability matters, permute the ID
  with a reversible bijection before encoding.
- **Hash partitioning** of codes avoids hot shards from sequential IDs.

## Failure handling

- Cache failure: redirects fall back to the store at higher latency.
- Store replica failure: reads and writes continue on the remaining replicas.
- Allocator failure: servers keep using their current blocks; new blocks wait.
