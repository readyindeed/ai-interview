"""The provider API key format check (M01 D14), shared by both key sources.

A key is 20 to 512 printable ASCII characters without whitespace (0x21-0x7E).
It is a format check only: whether the provider accepts the key is not known
until a call. A key that fails it is refused, never trimmed or repaired, so the
key in use is exactly the one the user wrote.

The two sources:

* a key entered in the UI (``PUT /api/settings/providers/{provider}/key``):
  the route answers 422 ``invalid_api_key_format``;
* an env key (``APP_OPENAI_API_KEY``, ``APP_BASETEN_API_KEY``): settings fail
  at startup, naming the variable (REA-116).

Why it matters (REA-116): HTTP clients refuse a header value with a control
character, such as the ``\\r`` a copy-paste or a CRLF file leaves behind. The
request never leaves the machine, LiteLLM reports a connection error, and the
gateway answers a retried ``provider_unavailable`` that points at the provider
instead of the key. Non-ASCII characters (a no-break or zero-width space) cannot
go into a header either.

This module imports nothing from the app, so ``app.config`` can use it.
"""

import re

# Printable ASCII without the space, 20 to 512 characters.
_KEY_FORMAT = re.compile(r"[\x21-\x7e]{20,512}")

API_KEY_FORMAT_RULE = "20 to 512 printable ASCII characters without spaces"


def is_valid_api_key(key: str) -> bool:
    """Whether ``key`` has the D14 format. ``fullmatch``, so a trailing newline fails too."""
    return _KEY_FORMAT.fullmatch(key) is not None
