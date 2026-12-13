<!-- REFDESIGN-CANARY-f04ad0ef071cc846 -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: chat messaging service

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- 50 million daily users, 2 billion messages per day, groups of up to 200.
- Text messages and read receipts; media links; no end-to-end encryption.
- About 12 million connected devices at peak.

## Components

1. **Connection servers** hold WebSocket connections and register each device in
   a **presence registry** (an in-memory store: device -> server, with a
   time-to-live refreshed by heartbeats).
2. **Chat service** receives a message, assigns the next per-chat sequence
   number, writes it to the **message store**, and acknowledges the sender.
3. **Message store:** a wide-column store partitioned by chat ID, clustered by
   sequence number, replicated three times.
4. **Delivery:** the chat service looks up each member's devices in the
   registry and pushes the message to their connection servers. Offline
   devices get a push notification.
5. **Sync:** a reconnecting device sends its last seen sequence number per chat
   and receives everything newer.

## Key decisions

- **Per-chat sequence numbers** for ordering, not client timestamps.
- **At-least-once delivery** with client-side de-duplication by message ID.
- **Store first, then deliver,** so an acknowledged message is never lost.

## Failure handling

- Connection server crash: devices reconnect with exponential backoff and
  jitter to another server and sync from their last sequence number.
- Chat service failure: the sender gets no acknowledgement and resends with the
  same message ID; the store ignores the duplicate.
