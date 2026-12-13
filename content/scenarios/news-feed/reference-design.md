<!-- REFDESIGN-CANARY-f75a63cd5d5a913f -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: social news feed

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- 300 million daily users, about 1,200 posts and 35,000 feed reads per second.
- Newest-first feed; ranking out of scope. Text and images.
- A post may take up to a minute to appear in followers' feeds.

## Components

1. **Post service** stores posts in a partitioned key-value store keyed by post
   ID; images go to object storage behind a CDN.
2. **Graph service** keeps the follow graph, partitioned by user ID, with both
   "followers of" and "following" lists.
3. **Fan-out workers** read new-post events from a queue and append the post ID
   to each follower's feed list in an in-memory store, capped at 500 entries.
4. **Feed service** reads a user's feed list, merges in recent posts from the
   few very popular accounts they follow, hydrates post IDs from a post cache
   and returns a page with a cursor.

## Key decisions

- **Hybrid fan-out:** accounts with more than 100,000 followers are not fanned
  out; their posts are pulled at read time.
- **Asynchronous fan-out** keeps publishing fast; the author's own feed shows
  the post at once.
- **Only active users** (seen in the last 30 days) get precomputed feeds.

## Failure handling

- Worker backlog: autoscale workers on queue depth; for recent posts, the feed
  service also pulls from followed accounts so freshness degrades gently.
- Feed store loss: feeds are rebuilt from the graph and post stores on demand.
