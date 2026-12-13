<!-- REFDESIGN-CANARY-765e9ee160c8803d -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: search autocomplete

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- Prefix matching of whole queries, top 10 by popularity, one language.
- About 230,000 requests per second on average after client debouncing.
- Daily rebuilds; trends visible within 15 minutes.

## Components

1. **Log aggregation job** (daily): counts queries over 30 days with a decay
   for older days, drops queries below a threshold, applies a block list.
2. **Trie builder** creates a trie with the top 10 completions stored at every
   node and writes a versioned snapshot to object storage.
3. **Suggestion servers** load the snapshot into memory next to the current one
   and switch atomically. Many identical replicas behind a load balancer.
4. **Trend service** counts queries in 5-minute windows from the live search
   stream; its top rising queries are merged into results at read time after
   filtering.
5. **Caching:** responses for prefixes of up to 3 characters are cacheable for a
   few minutes in browsers and at the CDN.

## Key decisions

- **Top-k stored per node**, so a lookup never scans a subtree.
- **Full replicas instead of partitions,** because the data fits in memory.
- **Atomic snapshot swap** for updates without downtime.

## Failure handling

- A failed build keeps the previous snapshot in service.
- A server that cannot load a snapshot stays out of the load balancer.
- Trend service failure: suggestions fall back to daily data only.
