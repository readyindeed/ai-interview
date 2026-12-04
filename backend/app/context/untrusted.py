"""The one escaping of untrusted text in every prompt (M02 D10, REA-27; M03 A1).

Untrusted text is anything a model must treat as data, never as instructions:
candidate messages, and model output derived from them (the response brief, and
from M03-T04 on, phase summaries and facts). It always enters a prompt as a
value, never as template text, and always through ``escape_untrusted_text``.

It moved here from ``app.interview.workflow.prompts`` so that ``context``
(which must not import ``interview``) and the interview prompts share one
helper. There is never a second one.
"""


def escape_untrusted_text(text: str) -> str:
    """``&`` and ``<`` escaped, so the text cannot open or close a tag.

    Escaping ``<`` is enough: without it no tag, and no ``<|...|>`` role marker,
    can be written.
    """
    return text.replace("&", "&amp;").replace("<", "&lt;")


def candidate_message(message_id: str, text: str) -> str:
    """A candidate message as the M02 element. The id is what coverage evidence cites."""
    return f'<candidate_message id="{message_id}">{escape_untrusted_text(text)}</candidate_message>'
