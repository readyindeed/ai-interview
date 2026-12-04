"""Context mechanisms (M03 D1): what a call may see, as prioritized items.

``context`` provides mechanisms only: the ``ContextItem`` / ``ContextPack``
shapes, the ports for token counting and summaries, the one escaping helper,
the schemas of stored summaries and context telemetry, and the token budget
(``budget``, ``limits``) with its compression order (``compression``). Which
inputs a call gets is a workflow decision: the interview's policies live in
``app.interview.context_policy``. ``context`` never imports ``interview``
(``tests/unit/test_context_boundary.py``).
"""
