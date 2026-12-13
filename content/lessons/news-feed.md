---
schema_version: 1
id: news-feed
scenario_id: news-feed
version: 1
title: "Lesson: fan-out and uneven audiences"
---

# Fan-out and uneven audiences

A news feed looks simple: show each person the latest posts from the accounts
they follow. The difficulty is that one post can have a handful of readers or
tens of millions, and the feed must load quickly either way.

## What to take from this lesson

- How to estimate fan-out: the work one post creates for its readers.
- The difference between building feeds when posts are written and when feeds
  are read.
- Why very popular accounts need special handling.
- How to page through a feed that keeps changing.

## 1. Agree on the feed

Decide the core functions (publish a post, read a feed) and the order of the
feed. Newest first is simple. A ranked feed needs a scoring step and usually
more candidate posts. Then decide how fresh the feed must be: if a post may take
a minute to appear, much of the work can happen in the background.

## 2. Estimate fan-out, not just traffic

Suppose 100 million posts per day and 200 followers on average. If every post is
copied into every follower's feed, that is 20 billion feed insertions per day,
far more than the number of posts. Averages also hide the tail: most accounts
have a few hundred followers, a few have tens of millions.

## 3. Two ways to build a feed

**Build on write (push).** When a post is published, background workers add its
ID to a stored feed for each follower. Reading is a single lookup. Publishing is
expensive for popular accounts, and feeds of people who never open the app are
built for nothing.

**Build on read (pull).** When someone opens the feed, the service collects
recent posts from every followed account and merges them. Publishing is cheap.
Reading is expensive for people who follow thousands of accounts.

**Mix them.** Many large systems push for ordinary accounts and pull for the
very popular ones, merging both lists when the feed is read.

## 4. Store each kind of data for how it is used

- Posts are looked up by ID; media goes to object storage and a CDN.
- The follow graph is queried both ways: "who follows X" for pushing, "whom
  does Y follow" for pulling.
- A stored feed is a short list of recent post IDs per person, often kept in
  memory and capped at a few hundred entries.

## 5. Page with a cursor

New posts arrive while someone scrolls. With page numbers, items shift and are
skipped or shown twice. A cursor ("continue after this post") stays stable.

## 6. Mistakes to avoid

- Picking push or pull without checking the follower distribution.
- Making the author wait while millions of feed entries are written.
- Rebuilding a ranked feed from scratch on every scroll.
- Storing images inside the post database.

## Practise

Start the news feed scenario and try to cover, in order: ordering and
freshness, the fan-out volume, how feeds are built and stored, and what happens
when a very popular account posts.
