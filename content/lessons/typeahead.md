---
schema_version: 1
id: typeahead
scenario_id: typeahead
version: 1
title: "Lesson: answering before the next keystroke"
---

# Answering before the next keystroke

Autocomplete has a very small time budget. A person types several characters per
second, and suggestions that arrive after the next keystroke are useless. The
design works because almost everything is computed in advance, so each request
is a quick lookup.

## What to take from this lesson

- How keystrokes multiply the request rate.
- Two structures for prefix lookups, and why the top results are precomputed.
- How an offline build turns search logs into suggestion data.
- How to update that data without interrupting service, and how to catch trends.

## 1. Decide what a suggestion is

The usual baseline: complete the typed prefix with whole past queries, ranked by
how often people searched for them, and show about ten. Spelling correction,
matching inside words and personalisation are extras. Decide a latency target
(suggestions within about 100 ms of a keystroke) and how fresh suggestions must
be. Also decide how harmful suggestions are filtered.

## 2. Count keystrokes, not searches

Five billion searches a day with four suggestion requests each, after the client
waits briefly between keystrokes (debouncing), is about 230,000 requests per
second. The data, though, can be small: a hundred million popular queries with
their counts is a few gigabytes and can fit in memory.

## 3. Find completions fast

A **trie** stores queries character by character; walking down the typed prefix
reaches every completion. For a short prefix, that subtree is huge, so scanning
it per request is too slow. The fix is to store the top ten completions at every
node during the build.

A **prefix table** does the same in a key-value store: each prefix maps directly
to its top-ten list.

## 4. Build offline, serve online

A periodic job reads the search logs, counts queries (giving older searches less
weight), removes unwanted ones and builds the structure. Servers load the new
version beside the old one and switch in one step, so no request ever sees a
half-built structure.

## 5. Scale and stay fresh

- If the data fits in memory, many identical **replicas** are simplest.
- Short prefixes are requested most; cache them in the browser, at a CDN or on
  the server.
- A daily build misses breaking news. A small real-time counter of recent queries
  can be merged into results between builds.

## 6. Mistakes to avoid

- Scanning all matches of a prefix on each request.
- A request per keystroke with no debouncing or caching.
- Partitioning by first letter, which overloads some servers.
- Rebuilding data in place while serving it.

## Practise

Start the search autocomplete scenario and try to cover, in order: ranking and
latency, requests per second, your lookup structure and build pipeline, and how
the system handles breaking news.
