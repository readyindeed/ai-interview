"""Synthetic prompts for the decision call. No interview data, no study material.

The system text is a short stand-in for the decision prompt: it names the
schema's fields, two checklist IDs and when the tool helps. Prompt quality is
out of scope (REA-40); the prompts only have to make a tool call likely
(``TWO_ESTIMATES``) or unnecessary (``NO_TOOL_NEEDED``).
"""

from typing import Any

SYSTEM = (
    "You are the decision step of a system design interview simulator. "
    "The interview is about a URL shortener and is in the capacity estimation phase. "
    "Checklist items: 'cap_traffic' (read and write QPS), 'cap_storage' (storage over time). "
    "Return the interview decision as JSON in the required schema. "
    "Use intent 'answer' for a normal candidate answer. Keep assessment_note and "
    "response_brief short. You may call estimate_capacity when the candidate gives "
    "numbers that need arithmetic; call it once per estimate."
)

TWO_ESTIMATES: list[dict[str, Any]] = [
    {"role": "system", "content": SYSTEM},
    {
        "role": "user",
        "content": (
            "Two estimates, please. Main service: 50 million daily active users, "
            "each reads 20 short links a day at about 2 KB per response and creates "
            "2 links a day at about 500 bytes; keep data 5 years with replication "
            "factor 3. Separately, the click-analytics service: 2 million daily active "
            "users, 100 writes per user per day of 1 KB, no reads, kept 30 days."
        ),
    },
]

NO_TOOL_NEEDED: list[dict[str, Any]] = [
    {"role": "system", "content": SYSTEM},
    {
        "role": "user",
        "content": (
            "Before I estimate anything: should I assume the read-to-write ratio is "
            "roughly 10 to 1, or would you like me to derive it?"
        ),
    },
]
