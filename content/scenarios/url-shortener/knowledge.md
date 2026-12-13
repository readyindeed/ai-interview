# Interviewer knowledge: URL shortener

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Core functions: create a short link, redirect from a short link.
- Common optional features: custom aliases, expiry, deleting links, click
  analytics, user accounts. Each one is a scope decision, not a must-have.
- Read/write ratio: redirects usually outnumber creations by 10:1 to 100:1 or
  more. A candidate should ask or state an assumption.
- Latency: a redirect is on the user's critical path, so it should be fast
  (tens of milliseconds at the server).
- Durability: a link that silently stops working is a serious failure.

## Capacity reasoning

- Example: 10 million new links per day is about 115 writes per second on
  average; peaks can be several times higher.
- With a 100:1 read ratio that is roughly 11,500 redirects per second on average.
- Storage: a row of a few hundred bytes times 10 million per day is a few GB per
  day, roughly 1-2 TB per year before replication. Exact numbers matter less
  than a clear, consistent method.
- Key space: 62 characters (a-z, A-Z, 0-9). Seven characters give about
  3.5 trillion codes, which is enough for many years at this rate.

## Generating short codes

Acceptable approaches, each with trade-offs:

- **Counter + base62 encoding.** Unique by construction. A single counter is a
  bottleneck and a single point of failure; ranges of IDs handed out to each
  server in blocks fix that. Sequential codes are guessable.
- **Random codes with a collision check.** Simple and not guessable. Needs a
  uniqueness check on insert (a unique constraint plus a retry). Collisions grow
  as the key space fills up.
- **Hash of the URL (truncated).** The same URL can map to the same code, which
  deduplicates, but truncation causes collisions that must be handled, and two
  users shortening one URL then share one link.

A candidate should explain how uniqueness is guaranteed, not just pick a method.

## Storage

- The core data is a key-value lookup: code -> long URL (plus metadata).
- A relational database or a key-value store are both reasonable. The choice
  should follow from the access pattern and scale the candidate described.
- Sharding by short code spreads the load evenly; a range-based scheme on
  sequential codes can create hot shards.

## Redirect path

- HTTP 301 (permanent) lets browsers cache the redirect, which saves load but
  hides later clicks from analytics. HTTP 302 (temporary) sends every click
  through the service. Either is valid if the candidate links it to the
  analytics requirement.
- A cache in front of the database (for example an in-memory cache with LRU
  eviction) absorbs most redirect traffic, because popular links are read far
  more often than others.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Relational database with block-allocated IDs

A replicated relational database stores `code -> long URL`. Each API server
leases a block of numeric IDs and encodes them in base62, so codes are unique
without a check on insert. Simple to reason about; sharding needs planning once
one primary is not enough.

### Key-value store with random codes

A distributed key-value store keyed by a random seven-character code. A
conditional insert ("only if absent") detects the rare collision, and the
server retries with a new code. Scales out easily and codes are not guessable;
the store's consistency settings decide how safe the collision check is.

### Pre-generated code pool

A background job fills a pool of unused codes ahead of time; the create path
takes one from the pool. Creation stays fast and never collides, at the cost of
an extra component that must not hand the same code out twice.

## Common mistakes

- Designing before asking about scale or features.
- No plan for code collisions or uniqueness.
- Ignoring that reads dominate, so no caching on the redirect path.
- One database server with no replication for data that must last years.
- Treating analytics as free: writing a row synchronously on every redirect
  slows the critical path. An asynchronous log or queue is the usual fix.
- Allowing any URL without abuse handling (malware, phishing). Mentioning it is
  a plus, not a requirement.
