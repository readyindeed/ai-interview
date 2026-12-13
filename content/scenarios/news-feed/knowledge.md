# Interviewer knowledge: social news feed

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Core functions: publish a post, read a feed of posts from followed accounts.
- Ordering: newest first is the simplest; a ranked feed adds a scoring step and
  usually a larger candidate set.
- Optional features: images and video, likes, comments, reshares, ads,
  notifications. Each one is a scope decision.
- Freshness: a delay of a few seconds to a minute before a post appears in
  followers' feeds is usually acceptable.
- Latency: the first page of the feed should load in a few hundred
  milliseconds.

## Capacity reasoning

- Example: 300 million daily users, each posting once every few days, is about
  100 million posts per day, roughly 1,000 to 1,500 posts per second.
- If each person opens the feed 10 times a day, that is 3 billion feed reads per
  day, about 35,000 per second on average.
- Fan-out: with 200 followers on average, 100 million posts a day become 20
  billion feed insertions per day if feeds are built on write.
- Follower counts are very uneven: most accounts have a few hundred followers,
  a few have tens of millions.

## Building feeds

- **Fan-out on write (push).** When a post is published, a background job
  inserts its ID into each follower's precomputed feed. Reads are fast and
  cheap. Writes are expensive for accounts with many followers, and work is
  wasted for followers who never log in.
- **Fan-out on read (pull).** When a reader opens the feed, the service fetches
  recent posts from every account they follow and merges them. Writes are
  cheap. Reads are slow for people who follow thousands of accounts.
- **Hybrid.** Push for ordinary accounts, pull for very popular ones, merged at
  read time. The usual answer at large scale.

## Storage

- Posts: a store keyed by post ID, partitioned for write throughput. Media goes
  to object storage, referenced by URL.
- Follow graph: who follows whom, queried both ways.
- Precomputed feeds: a list of recent post IDs per user, often kept in an
  in-memory store and capped at a few hundred entries.
- Cursor-based pagination (an ID or timestamp to continue from) works better
  than page numbers when new posts keep arriving.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Push with a cap for popular accounts

All feeds are precomputed on write by background workers reading from a queue.
Accounts above a follower threshold are not fanned out; their recent posts are
merged in when a feed is read. Fast reads for most users; two code paths to
maintain.

### Pull with aggressive caching

Feeds are assembled on read from each followed account's recent posts, which
are cached per author. Simple writes and no wasted work for inactive users;
reads cost more and need careful caching for people who follow many accounts.

### Precompute only for active users

Fan-out on write only for users who opened the app recently; a returning
inactive user's feed is built on read once and then kept warm. Saves storage
and work; the first open after a long break is slower.

## Common mistakes

- Choosing push or pull without looking at how followers are distributed.
- Writing one row per follower synchronously while the author waits.
- Recomputing a ranked feed from scratch on every scroll.
- Page-number pagination that skips or repeats posts as new ones arrive.
- Ignoring media: storing images in the post database instead of object
  storage and a CDN.
