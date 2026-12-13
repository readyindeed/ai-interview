---
schema_version: 1
id: web-crawler
scenario_id: web-crawler
version: 1
title: "Lesson: crawling politely at scale"
---

# Crawling politely at scale

A crawler is a loop: take a URL, download the page, find its links, add the new
ones to the list, repeat. Running that loop for billions of pages raises three
questions: which URL comes next, how to avoid fetching the same thing twice, and
how to be fast overall while staying gentle with each site.

## What to take from this lesson

- How to turn a page target into fetches per second, bandwidth and storage.
- What the frontier is and why it needs one queue per host.
- How URL normalisation and a seen-set prevent repeated work.
- How to split a crawl across machines without breaking politeness.

## 1. Agree on the goal

Ask what the pages are for. A search index needs text and links and a revisit
policy; an archive needs exact copies. Decide which content types you collect,
how many pages, and how fresh they must be. Politeness is a requirement, not an
extra: respect robots.txt and limit requests to each site.

## 2. Estimate

Five billion pages a month is about 2,000 pages per second. At about 100 KB per
page, that is roughly 200 MB/s of download bandwidth and about 500 TB of storage
per month before compression. These numbers tell you that many machines are
needed and that storage must be compressed and distributed.

## 3. The frontier

The frontier holds the URLs waiting to be fetched. Two needs shape it:

- **Priority:** important pages and pages that change often should come first.
- **Politeness:** requests to one host must be spaced out.

A common structure is one queue per host, plus a list of hosts ordered by the
earliest time each may be contacted again. A fetcher takes the next host that is
ready, fetches one URL from its queue and puts the host back with a new time.

## 4. Do not fetch the same thing twice

The same page can appear under many URLs: different letter case in the host,
fragments, tracking parameters. Normalise URLs before checking them. Then check a
set of URLs already seen. At tens of billions of URLs, store hashes, and consider
a Bloom filter: a compact structure that can say "definitely not seen" or
"probably seen".

Different URLs can also return the same content. A hash of the content finds
exact copies.

## 5. Spread the work

Splitting URLs across machines by a hash of the **host** keeps all of a site's
URLs on one machine, so that machine alone controls how often the site is
contacted. Splitting by URL instead would let many machines hit one site at once.

Watch for traps: sites that generate endless links, such as calendars or
ever-changing query parameters. Per-host page budgets and depth limits stop them.

## 6. Mistakes to avoid

- No per-host limit.
- Checking raw, un-normalised URLs.
- One in-memory queue on one machine.
- Ignoring robots.txt.

## Practise

Start the web crawler scenario and try to cover, in order: purpose and
politeness, fetch rate and storage, the frontier and seen-URL check, and how
machines share the work without overloading a site.
