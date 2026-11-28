"""The AI boundary: provider-neutral contracts, the adapter port and the gateway.

Code outside this package imports only ``contracts``, ``errors``, ``ports`` and
``gateway``. Adapter implementations (``fake`` today, the LiteLLM adapter in
M01) are chosen and wired explicitly; nothing else imports them. See README.md.
"""
