# Interviewer knowledge: search autocomplete

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Matching: prefix matching of whole queries is the usual baseline; matching
  inside words, spelling correction and personalisation are extras.
- Ranking: by how often a query was searched, possibly weighted towards recent
  searches.
- Number of suggestions: often 5 to 10.
- Latency: suggestions should appear within about 100 ms of a keystroke, so the
  server side has a few tens of milliseconds.
- Freshness: daily updates are often fine, but news events need faster updates.
- Filtering: offensive or harmful suggestions should be removed.

## Capacity reasoning

- Example: 5 billion searches per day with about 4 suggestion requests per
  search (after client-side debouncing) is 20 billion requests per day, about
  230,000 per second on average and more at peak.
- Data: the distinct queries worth suggesting are a small part of all queries.
  Keeping, for example, 100 million queries of about 30 bytes with counts is a
  few GB, which fits in memory on one machine; replicas are needed for load.
- Precomputing the top 10 for every prefix multiplies storage by up to the
  average query length: tens of GB rather than a few. That still fits in the
  memory of one large server, but no longer of a small one.

## Data structures

- **Trie:** one node per character; walking down the typed prefix finds the
  subtree of matches. Searching the whole subtree for the top results is too
  slow for short prefixes, so each node usually stores its top-k completions.
- **Prefix table:** a key-value map from each prefix (up to a maximum length) to
  its precomputed top-k list. Simple to store in a key-value store and to
  partition.
- Short prefixes are read most often and have the largest candidate sets; they
  benefit most from caching.

## Building and serving

- An offline job aggregates the query logs (for example the last 30 days, with
  a decay for older queries), filters unwanted queries, builds the structure and
  publishes it.
- Servers load the new version next to the old one and switch atomically, so no
  request sees a half-built structure.
- Browsers can cache responses for short prefixes; a CDN can cache them too.
- A real-time path counts recent queries in short windows to surface trends
  between builds.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### In-memory trie with top-k per node

Each suggestion server holds a full trie in memory with the top completions
stored at every node, rebuilt offline and swapped in. Lookups take microseconds;
memory per server limits how much data fits, and every replica holds a copy.

### Prefix table in a distributed key-value store

A batch job writes "prefix -> top-k list" into a key-value store partitioned by
prefix; stateless servers look prefixes up, with a cache in front for short
prefixes. Scales to large data and many languages; each lookup is a network
call, so caching matters.

### Search index with prefix queries

Queries are stored in a search engine that supports prefix queries and sorts by
a popularity field. Flexible matching (inside words, typos) comes for free;
latency is higher and needs careful tuning and caching.

## Common mistakes

- Scanning all completions of a prefix on every request instead of precomputing
  the top results.
- One request per keystroke with no debouncing or caching.
- Range partitioning by first letter, which makes some partitions far busier.
- Rebuilding the data in place while it is being served.
- No plan for filtering harmful suggestions.
