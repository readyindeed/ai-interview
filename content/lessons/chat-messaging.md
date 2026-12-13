---
schema_version: 1
id: chat-messaging
scenario_id: chat-messaging
version: 1
title: "Lesson: real-time delivery you can trust"
---

# Real-time delivery you can trust

A chat service must do two things that pull in different directions: deliver a
message within a second, and never lose it. This lesson covers how servers push
messages to devices, how a message finds the right server, and how ordering and
retries keep a conversation consistent.

## What to take from this lesson

- Why chat uses long-lived connections instead of polling.
- How to find which server holds a recipient's connection.
- How to order messages within a chat without trusting device clocks.
- How acknowledgements, retries and message IDs prevent loss and duplicates.

## 1. Pin down the promises

Decide the chat types (one-to-one, groups, the largest group size) and the
delivery promises: no lost messages, the same order for everyone in a chat, and
messages for offline people delivered later. Features such as read receipts,
presence, media and encryption are each a separate scope decision.

## 2. Count connections, not only messages

Fifty million daily users sending 40 messages each is about 23,000 messages per
second on average. The less obvious number is connections: if a quarter of them
are online at peak, about 12 million devices hold an open connection. That
number decides how many connection servers you need.

## 3. Push over a long-lived connection

Polling every second wastes requests and still adds delay. A persistent
connection, such as a WebSocket, lets the server push a message as soon as it
arrives. The servers that hold these connections are stateful: each knows only
its own devices. A registry that maps each device to its server, refreshed by
heartbeats, lets the rest of the system find a recipient.

## 4. Store first, then deliver

A safe send path is:

1. the sender's device sends the message with a unique ID;
2. the service stores it and assigns the next number in that chat's sequence;
3. the service acknowledges the sender;
4. the service pushes the message to each recipient's connection server.

A device that was offline asks, when it reconnects, for everything after the
last sequence number it has seen.

## 5. Order and retries

Device clocks can be minutes apart, so they cannot order messages. A sequence
number per chat, assigned by the service that owns that chat, gives everyone the
same order. A global order across all chats is unnecessary.

Networks drop messages. If a device does not acknowledge a message, the server
sends it again. The unique message ID lets the device ignore a copy it already
has. This is called at-least-once delivery with de-duplication.

## 6. Mistakes to avoid

- Polling for new messages from every client.
- No way to find the server that holds a recipient's connection.
- Ordering by the sender's clock.
- Treating "written to the socket" as "delivered".

## Practise

Start the chat messaging scenario and try to cover, in order: delivery
promises, the number of connections, the send path through your components, and
what happens when a connection server restarts.
