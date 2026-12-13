# Design a Distributed Rate Limiter

A company runs a public API behind many stateless API servers. Some clients send
far more requests than their plan allows, and a few have overloaded the service
by accident.

Design a rate limiter that:

- limits how many requests each client may send in a period of time;
- applies the same limit to a client whichever API server receives a request;
- adds as little delay as possible to requests that are allowed.

The API handles hundreds of thousands of requests per second at peak.

Start by asking about the requirements you need before you design anything.
You decide what a limit is attached to, how strict it must be and which
trade-offs you accept.
