---
schema_version: 1
id: url-shortener
scenario_id: url-shortener
version: 1
title: "Lesson: short links and read-heavy lookups"
---

# Short links and read-heavy lookups

A URL shortener is a small system with one very busy path. It is a good first
practice problem because almost every design decision follows from two facts:
people open links far more often than they create them, and a link must keep
working for years.

## What to take from this lesson

- How to turn a daily volume into requests per second and storage per year.
- Three ways to make short codes unique, and what each one costs.
- Why the read path gets the most attention, and what a cache does for it.
- Which redirect status code to choose, and how that ties back to requirements.

## 1. Pin down the problem first

Before drawing boxes, decide what the system must do. The core is two
operations: create a short link for a long URL, and redirect from a short link.
Everything else, such as custom aliases, expiry dates, click statistics or user
accounts, is a scope decision. Say out loud which ones you include. Leaving a
feature out on purpose is a good answer; forgetting to decide is not.

Then name the qualities that matter. For a shortener they are usually:

- **Fast redirects.** A person clicked a link and is waiting.
- **Durability.** A link printed on a poster must still work next year.
- **Availability of reads** matters more than availability of writes. A short
  outage of link creation is annoying; broken links everywhere are worse.

## 2. Estimate with a method, not a guess

Pick round numbers and show each step. Suppose 10 million new links a day.

- A day has about 86,400 seconds, call it 100,000. So 10 million a day is about
  100 writes per second on average. Peaks are often a few times the average.
- If each link is opened 100 times, redirects are about 10,000 per second.
- If one stored link takes about 500 bytes, a day adds about 5 GB, and a year
  about 2 TB before replication.

The exact numbers matter less than a clear chain of reasoning you can adjust
when the interviewer changes an assumption.

**Check the key space.** With the 62 characters `a-z`, `A-Z` and `0-9`, a code
of length *n* gives 62 to the power *n* combinations. Six characters give about
57 billion, seven give about 3.5 trillion. Compare that with how many links you
expect over the system's lifetime.

## 3. Make codes unique

There are three common approaches. Each one is acceptable if you explain how it
stays correct.

| Approach | How uniqueness is kept | Costs |
|---|---|---|
| Counter, encoded in base62 | Every number is used once | A single counter is a bottleneck; hand out blocks of numbers to each server instead. Codes are sequential, so they are easy to guess. |
| Random code | Insert only if the code is free; retry on a clash | Needs a reliable "insert if absent" in the data store. Clashes become more likely as the key space fills. |
| Hash of the long URL, cut short | Detect clashes and change the input | The same URL can map to the same code, which may or may not be what you want. |

A strong answer does not stop at naming an approach. It says what happens when
two servers create a link at the same moment.

## 4. Design for the read path

The data is a simple lookup from code to long URL, so a relational database or
a key-value store both work. What makes the design scale is how you serve reads:

- A **cache** in front of the store keeps popular codes in memory. Because a
  small share of links gets most of the clicks, even a modest cache absorbs a
  large share of the traffic.
- **Replicas** of the store let reads continue when one machine fails.
- **Partitioning** by code spreads data evenly once one machine is not enough.
  Watch out for range partitioning on sequential codes: new links would all land
  on the same partition.

## 5. Choose the redirect status code

- **301 (permanent):** browsers may remember the redirect and skip your service
  next time. Less load, but you no longer see those clicks.
- **302 (temporary):** every click goes through your service, so you can count
  it or change the destination later.

Neither is right in general. Choose based on whether you promised click
statistics in the requirements.

## 6. Mistakes to avoid

- Designing before agreeing on scale and features.
- No plan for two links ending up with the same code.
- Treating reads and writes the same, so the busy path gets no cache.
- Recording a click by writing to the database during the redirect. Send it to
  a log or queue and process it later, so the redirect stays fast.

## Practise

Start the URL shortener scenario and try to cover, in order: the requirements
you decided on, the numbers behind your design, how codes stay unique, and how
the redirect path survives a very popular link.
