# Interviewer knowledge: web crawler

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Purpose: building a search index (most common), archiving, or monitoring.
  The purpose decides what is stored and how fresh it must be.
- Content: HTML only, or also images, PDFs and other documents.
- Scale: for example 5 billion pages per month.
- Freshness: news sites change hourly, most pages rarely; a revisit policy can
  depend on how often a page changed before.
- Politeness: respect robots.txt rules, limit requests per host, identify the
  crawler with a user agent string.

## Capacity reasoning

- Example: 5 billion pages per month is about 170 million per day, roughly
  2,000 pages per second on average.
- With an average page of 100 KB, that is about 200 MB/s, or 1.6 Gbit/s of
  download bandwidth.
- Storage: 5 billion pages times 100 KB is about 500 TB per month before
  compression. Compression typically saves well over half for HTML.
- Metadata per URL (status, last fetch time, content hash) is small, but there
  can be tens of billions of known URLs.

## Building blocks

- **Frontier:** the store of URLs to fetch, with priorities (important or
  frequently changing pages first) and per-host queues for politeness.
- **Fetchers:** download pages with timeouts, follow redirects, check
  robots.txt (cached per host).
- **DNS:** resolution can become a bottleneck; a local caching resolver helps.
- **Parser:** extracts links and text, normalises URLs (lowercase host, remove
  fragments, sort or drop tracking parameters).
- **Seen-URL check:** a large set of URL hashes, often with a Bloom filter in
  front for a fast "probably seen" answer.
- **Content de-duplication:** a hash of the content finds exact copies;
  similarity hashes find near copies.
- **Storage:** page content in object storage or a distributed file system,
  metadata in a scalable key-value store.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Partition by host

URLs are assigned to crawler machines by a hash of their host name. Each machine
owns the frontier, politeness state and robots.txt cache for its hosts, so no
coordination is needed between machines to respect per-host limits. Very large
hosts can make some machines busier than others.

### Central frontier service with stateless fetchers

A shared frontier service hands out batches of URLs to stateless fetcher
workers, enforcing per-host delays centrally. Fetchers scale freely and can be
replaced at any time; the frontier service must scale and is a critical
component.

### Batch crawl rounds

The crawl runs in rounds: each round takes the URLs due for fetching, splits
them into per-host lists, fetches them in parallel, and produces new URLs for
the next round with a large batch job. Simple to reason about and to restart;
freshness is limited by the round length.

## Common mistakes

- No per-host limit, so one site receives hundreds of requests per second.
- Checking "seen" on raw URLs, so small variations create endless duplicates.
- One global queue in memory on one machine.
- Ignoring robots.txt.
- No protection against traps, such as endless calendars or session IDs in URLs.
