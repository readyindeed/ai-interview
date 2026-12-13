# Interviewer knowledge: notification system

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Channels: mobile push (through the platform push services), email and text
  messages (through external providers). In-app notifications are optional.
- Types: urgent, transactional messages (login codes, payment alerts) against
  bulk or marketing ones (digests, campaigns). They need different latency and
  priority.
- Preferences: users can opt out per channel and per category; some
  transactional messages may be exempt. Quiet hours are a common extra.
- Delivery promises: external providers make exactly-once delivery impossible to
  guarantee. Usually the goal is "at least once, with duplicates minimised".
- Latency: urgent messages within seconds; bulk messages within hours is fine.

## Capacity reasoning

- Example: 100 million users with an average of 5 notifications per day is 500
  million per day, about 6,000 per second on average.
- Campaigns create spikes: 80 million emails scheduled at one time is far above
  the average and usually above the provider's sending limit, so the system
  must spread them out.
- Text messages cost money per message; email and push are much cheaper. The
  channel mix affects cost and provider limits.
- Each notification record with its status is a few hundred bytes; keeping 90
  days of history (about 45 billion records) is about ten to twenty terabytes.

## Building blocks

- **Intake API:** validates requests, assigns an ID, accepts an idempotency key
  from the caller so that a retried request does not create a second
  notification.
- **Queues:** decouple intake from sending, absorb spikes and allow separate
  lanes per priority or channel.
- **Workers per channel:** load the user's preferences and contact details,
  render the template, call the provider.
- **Provider calls:** time out, retry with backoff for temporary errors, stop
  retrying permanent ones (an invalid address), and use a circuit breaker or
  second provider for outages.
- **Status tracking:** record sent, delivered, bounced and failed; disable
  contacts that keep bouncing.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Priority queues per channel

One queue per channel and priority (for example email-urgent, email-bulk).
Separate worker pools drain each queue, so a large campaign never delays a
login code. Simple to reason about; more queues and pools to operate.

### Single pipeline with a scheduler

All requests go into one durable queue; a scheduler service picks the next
messages by priority and per-provider sending budget and hands them to channel
workers. Fewer moving parts for teams to understand; the scheduler is a central
component that must scale and fail over.

### Event-driven fan-out from domain events

Product services publish domain events (order shipped, payment failed); the
notification service subscribes and decides which events become notifications
for whom. Teams do not call an API directly; the mapping rules become part of
the notification service and need careful ownership.

## Common mistakes

- Sending synchronously inside the caller's request.
- One queue for everything, so bulk sends delay urgent messages.
- Retrying forever, or retrying permanent errors such as invalid addresses.
- Promising exactly-once delivery through external providers.
- Ignoring user preferences or legal opt-out rules for marketing messages.
