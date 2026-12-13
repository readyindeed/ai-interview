# Interviewer knowledge: chat messaging service

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Core functions: send a message, receive it in real time, read history.
- Chat types: one-to-one and groups; the maximum group size changes the design
  a lot.
- Delivery: no lost messages, order preserved within a chat, messages for
  offline users delivered when they come back.
- Optional features: read receipts, typing indicators, online presence, media,
  push notifications, end-to-end encryption, search. Each one is a scope
  decision.
- Latency: delivery within about a second for online recipients.

## Capacity reasoning

- Example: 50 million daily users sending 40 messages a day is 2 billion
  messages per day, about 23,000 per second on average, with peaks several
  times higher.
- If a quarter of daily users are online at peak, that is about 12 million open
  connections. One server can hold tens to hundreds of thousands of idle
  connections, so this needs on the order of a hundred connection servers.
- Storage: 2 billion messages of about 200 bytes is about 400 GB per day,
  roughly 150 TB per year before replication. Media is stored separately.

## Real-time delivery

- **Persistent connections** (WebSocket or a similar long-lived connection) let
  the server push messages at once. Polling wastes requests and adds delay;
  long polling is a workable fallback.
- Connection servers are stateful: each holds a set of open connections. A
  registry (user or device -> connection server) lets the sending side find the
  right server.
- A message is acknowledged by the server once stored, and by the recipient's
  device once received. Unacknowledged messages are sent again; a unique
  message ID lets clients drop duplicates.

## Ordering

- A global order across all chats is unnecessary and expensive. Order matters
  within one chat.
- A per-chat sequence number, assigned by the service that owns that chat, gives
  a consistent order. Timestamps from client devices are unreliable.

## Storage

- The dominant query is "recent messages of chat X, newest first, paged". A
  wide-column or key-value store partitioned by chat ID and sorted by sequence
  number fits it well. A relational database works at smaller scale.
- Offline delivery: each device tracks the last sequence number it has seen per
  chat and asks for everything after it when it reconnects.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Connection servers with a routing registry

Clients hold WebSocket connections to connection servers. A chat service stores
each message, assigns a sequence number and looks up each recipient's
connection server in a registry to push it. Direct and fast; the registry must
stay accurate as devices reconnect.

### Publish-subscribe per chat

Each chat is a topic on a message broker. Connection servers subscribe to the
topics of the users connected to them and forward messages. Routing is handled
by the broker; very many small topics and subscription churn must be managed.

### Inbox per user

Each message is written into an inbox for every recipient device, and devices
read their inbox (pushed when online, pulled when reconnecting). Simple offline
handling and multi-device support; writes multiply with group size, so large
groups need a different path.

## Common mistakes

- Polling for new messages every second from every client.
- No plan for finding which server holds the recipient's connection.
- Ordering messages by the sender device's clock.
- Treating "sent to the socket" as "delivered" with no acknowledgement.
- Designing group chats as one message per member without checking group size.
