<!-- REFDESIGN-CANARY-7dd421178aad47ca -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: web crawler

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- Search indexing, HTML only, 5 billion pages per month (about 2,000 per second).
- Average page 100 KB; revisits every 1 to 30 days depending on change rate.
- At most one request per host every few seconds, or the robots.txt delay.

## Components

1. **Coordinator** assigns hosts to crawler nodes by a hash of the host name.
2. **Crawler nodes** (about 50): each keeps a frontier for its hosts in a local
   store, one queue per host plus a heap of hosts ordered by the next time they
   may be fetched.
3. **Fetchers** on each node take the next ready host, fetch one URL, honour
   robots.txt (cached for a day) and use a local caching DNS resolver.
4. **Parser** extracts and normalises links; links to hosts owned by other
   nodes are sent to those nodes in batches.
5. **Seen-URL store:** a Bloom filter per node backed by a key-value store of
   URL hashes, with last fetch time and content hash.
6. **Content store:** compressed pages in object storage, indexed by URL hash;
   metadata in a key-value store for the indexer.

## Key decisions

- **Host-based partitioning** makes politeness local to one node.
- **Normalisation plus hashing** before the seen check limits duplicates.
- **Per-host budgets and depth limits** stop traps.

## Failure handling

- Node failure: its hosts are reassigned; frontiers are rebuilt from the
  metadata store (URLs due for fetching), accepting some repeated fetches.
- Slow host: timeouts and a growing per-host delay; the host is skipped for a
  while after repeated failures.
