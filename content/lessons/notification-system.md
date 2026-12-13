---
schema_version: 1
id: notification-system
scenario_id: notification-system
version: 1
title: "Lesson: queues, priorities and unreliable providers"
---

# Queues, priorities and unreliable providers

A notification service sits between many internal teams and a few external
providers that deliver push messages, emails and text messages. Most of the
design is about not making anyone wait, keeping urgent messages fast, and
behaving well when a provider you do not control misbehaves.

## What to take from this lesson

- Why notification requests go through queues.
- How to keep a login code fast while a large campaign is sending.
- How to retry safely without sending the same message twice.
- What delivery promises you can and cannot make with external providers.

## 1. Separate urgent from bulk

A one-time login code and a weekly summary are both "notifications", but a user
waits for the first one and barely notices the second. Decide the channels in
scope, which categories are urgent, and what users can opt out of.

## 2. Estimate the peaks, not only the average

One hundred million users with five notifications a day is about 6,000 per
second on average. A campaign to 80 million users scheduled for one minute is a
very different number, and usually above what an email or text message provider
accepts. Such campaigns must be spread over time. Text messages also cost money
per message, so the channel mix matters.

## 3. Accept quickly, send later

The intake API validates the request, stores it and puts it on a queue. The
calling team gets an ID back at once. Workers take requests from the queue,
check the user's preferences and contact details, render the message from a
template and call the provider.

If a caller retries a request after a timeout, an idempotency key in the request
lets the service return the existing notification instead of creating a second
one.

## 4. Give urgent traffic its own lane

If everything shares one queue, a campaign of millions of emails sits in front
of a login code. Separate queues, or a scheduler that always serves urgent work
first, keep the urgent path fast whatever bulk work is waiting.

## 5. Retry carefully

Providers time out and fail.

- Retry temporary errors with growing delays (exponential backoff), not in a
  tight loop.
- Do not retry permanent errors such as an invalid address.
- Stop calling a provider that keeps failing for a while (a circuit breaker),
  and fail over to a second provider for urgent messages.

When a call times out, you cannot know whether the provider already sent the
message. That is why exactly-once delivery cannot be promised; aim for
at-least-once with as few duplicates as possible.

## 6. Mistakes to avoid

- Sending inside the caller's request.
- One queue for urgent and bulk messages.
- Retrying forever or retrying invalid addresses.
- Ignoring opt-outs.

## Practise

Start the notification system scenario and try to cover, in order: channels and
priorities, the campaign peak, the path from request to provider, and what
happens when the email provider fails.
