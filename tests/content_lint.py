"""The content lint rules (REA-154), used by ``tests/unit/test_content_lint.py``.

Small pure functions, so each rule can be tested on hand-made input before it
runs over the catalog. The rules and why they exist are in the test module's
docstring.
"""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

# --- Rule 1 ------------------------------------------------------------------------------

# M06 A21: Problem Introduction has no criterion, so the phase gets no score.
PHASES_WITHOUT_CRITERION = frozenset({"problem_introduction"})


def phases_missing_a_criterion(
    required_by_phase: Mapping[str, Sequence[str]], criterion_phases: Collection[str]
) -> list[str]:
    """The phases, in the given order, that have a required checklist item but no
    rubric criterion."""
    return [
        phase
        for phase, required in required_by_phase.items()
        if required and phase not in criterion_phases and phase not in PHASES_WITHOUT_CRITERION
    ]


# --- Rule 2 ------------------------------------------------------------------------------

# Products never belong in a checklist label: the label would demand one vendor.
PRODUCTS = (
    "Redis",
    "Memcached",
    "Kafka",
    "RabbitMQ",
    "SQS",
    "Kinesis",
    "Pulsar",
    "Cassandra",
    "PostgreSQL",
    "Postgres",
    "MySQL",
    "MongoDB",
    "DynamoDB",
    "HBase",
    "Bigtable",
    "Spanner",
    "S3",
    "Elasticsearch",
    "ZooKeeper",
    "etcd",
    "Nginx",
    "CloudFront",
    "Akamai",
    "APNs",
    "FCM",
    "Twilio",
    "SendGrid",
    "FFmpeg",
)

# Techniques may be named only as an example or beside an alternative.
TECHNIQUES = (
    "trie",
    "CDN",
    "WebSocket",
    "long polling",
    "server-sent events",
    "token bucket",
    "leaky bucket",
    "sliding window",
    "fixed window",
    "Bloom filter",
    "consistent hashing",
    "base62",
    "LRU",
    "HLS",
    "MPEG-DASH",
    "gRPC",
    "Merkle tree",
    "CRDT",
    "operational transform",
    "two-phase commit",
    "Paxos",
    "Raft",
)

_EXAMPLE = re.compile(r"\b(such as|for example|e\.g\.)", re.IGNORECASE)


def _term(name: str) -> re.Pattern[str]:
    # A plural "s" is allowed; a longer word that contains the term is not it.
    return re.compile(rf"\b{re.escape(name)}s?\b", re.IGNORECASE)


_PRODUCTS = [_term(name) for name in PRODUCTS]
_TECHNIQUES = [_term(name) for name in TECHNIQUES]


def _as_example_or_alternative(label: str, match: re.Match[str]) -> bool:
    before = label[: match.start()]
    after = label[match.end() :]
    if _EXAMPLE.search(before):
        return True
    alternative_before = re.search(r"\bor\s+(?:an?\s+|the\s+)?$", before, re.IGNORECASE)
    alternative_after = re.match(r"\s+or\b", after, re.IGNORECASE)
    return alternative_before is not None or alternative_after is not None


def prescriptive_labels(labels: Iterable[str]) -> list[str]:
    """The labels that name a product, or a technique as the only acceptable answer."""
    found = []
    for label in labels:
        if any(p.search(label) for p in _PRODUCTS) or any(
            not _as_example_or_alternative(label, m)
            for pattern in _TECHNIQUES
            for m in pattern.finditer(label)
        ):
            found.append(label)
    return found


# --- Rule 3 ------------------------------------------------------------------------------

# The text says "about" and rounds; a larger gap is an error, not rounding.
TOLERANCE = 0.15
DAY_SECONDS = 86_400


@dataclass(frozen=True)
class Claim:
    """Numbers in ``knowledge.md`` that must agree.

    ``phrases`` are quoted from the file (whitespace is normalised, so a phrase
    may span a line break). ``computed`` is the arithmetic from the inputs the
    phrases state; ``stated`` is the result the text gives, or a stated range.
    Units are decimal (1 GB = 10^9 bytes), as in the content.
    """

    phrases: tuple[str, ...]
    computed: float
    stated: float | tuple[float, float]


def _normalise(text: str) -> str:
    return " ".join(text.split())


def claim_errors(text: str, claim: Claim) -> list[str]:
    """What is wrong with ``claim`` in ``text``: a missing phrase or a wrong number."""
    body = _normalise(text)
    errors = [
        f"phrase not found: {phrase!r}"
        for phrase in claim.phrases
        if _normalise(phrase) not in body
    ]
    low, high = claim.stated if isinstance(claim.stated, tuple) else (claim.stated, claim.stated)
    if not low * (1 - TOLERANCE) <= claim.computed <= high * (1 + TOLERANCE):
        stated = f"{low:g}" if low == high else f"{low:g} to {high:g}"
        errors.append(
            f"stated {stated} but the arithmetic gives {claim.computed:.1f} "
            f"(tolerance {TOLERANCE:.0%})"
        )
    return errors


KNOWLEDGE_CLAIMS: dict[str, tuple[Claim, ...]] = {
    "chat-messaging": (
        Claim(
            ("50 million daily users sending 40 messages a day is 2 billion messages per day",),
            50e6 * 40,
            2e9,
        ),
        Claim(("2 billion messages per day, about 23,000 per second",), 2e9 / DAY_SECONDS, 23_000),
        Claim(
            ("a quarter of daily users are online at peak, that is about 12 million open",),
            50e6 / 4,
            12e6,
        ),
        Claim(
            ("2 billion messages of about 200 bytes is about 400 GB per day",),
            2e9 * 200 / 1e9,
            400,
        ),
        Claim(("400 GB per day, roughly 150 TB per year",), 400 * 365 / 1e3, 150),
    ),
    "file-sync-storage": (
        Claim(("50 million users with 10 GB used on average is 500 PB",), 50e6 * 10e9 / 1e15, 500),
        Claim(
            ("each user changes 20 files a day, that is 1 billion changes per day",),
            50e6 * 20,
            1e9,
        ),
        Claim(("1 billion changes per day, about 12,000 per second",), 1e9 / DAY_SECONDS, 12_000),
    ),
    "news-feed": (
        Claim(
            ("100 million posts per day, roughly 1,000 to 1,500 posts per second",),
            100e6 / DAY_SECONDS,
            (1_000, 1_500),
        ),
        Claim(
            (
                "300 million daily users",
                "opens the feed 10 times a day, that is 3 billion feed reads per day",
            ),
            300e6 * 10,
            3e9,
        ),
        Claim(
            ("3 billion feed reads per day, about 35,000 per second",), 3e9 / DAY_SECONDS, 35_000
        ),
        Claim(
            ("200 followers on average, 100 million posts a day become 20 billion",),
            100e6 * 200,
            20e9,
        ),
    ),
    "notification-system": (
        Claim(
            ("100 million users with an average of 5 notifications per day is 500 million",),
            100e6 * 5,
            500e6,
        ),
        Claim(("500 million per day, about 6,000 per second",), 500e6 / DAY_SECONDS, 6_000),
        Claim(("90 days of history (about 45 billion records)",), 500e6 * 90, 45e9),
    ),
    "rate-limiter": (
        Claim(
            ("500,000 requests per second at peak means 500,000 limit checks per second",),
            500_000 * 1,
            500_000,
        ),
        Claim(
            ("With 10 million active keys and about 100 bytes per counter, state is about 1 GB",),
            10e6 * 100 / 1e9,
            1,
        ),
    ),
    "typeahead": (
        Claim(
            (
                "5 billion searches per day with about 4 suggestion requests per search",
                "is 20 billion requests per day",
            ),
            5e9 * 4,
            20e9,
        ),
        Claim(
            ("20 billion requests per day, about 230,000 per second",),
            20e9 / DAY_SECONDS,
            230_000,
        ),
    ),
    "url-shortener": (
        Claim(
            ("10 million new links per day is about 115 writes per second",),
            10e6 / DAY_SECONDS,
            115,
        ),
        Claim(
            ("With a 100:1 read ratio that is roughly 11,500 redirects per second",),
            10e6 / DAY_SECONDS * 100,
            11_500,
        ),
        Claim(("62 characters", "Seven characters give about 3.5 trillion codes"), 62**7, 3.5e12),
    ),
    "video-streaming": (
        Claim(
            ("about 4 GB per hour for a 1080p original (roughly 9 Mbit/s)",),
            4e9 * 8 / 3600 / 1e6,
            9,
        ),
        Claim(
            ("300,000 hours uploaded per day", "about 1.2 PB per day of originals"),
            300_000 * 4e9 / 1e15,
            1.2,
        ),
        Claim(
            ("5 million concurrent viewers at an average of 3 Mbit/s is 15 Tbit/s",),
            5e6 * 3e6 / 1e12,
            15,
        ),
    ),
    "web-crawler": (
        Claim(("5 billion pages per month is about 170 million per day",), 5e9 / 30, 170e6),
        Claim(
            ("170 million per day, roughly 2,000 pages per second",), 5e9 / 30 / DAY_SECONDS, 2_000
        ),
        Claim(
            ("With an average page of 100 KB, that is about 200 MB/s, or 1.6 Gbit/s",),
            5e9 / 30 / DAY_SECONDS * 100e3 / 1e6,
            200,
        ),
        Claim(("about 200 MB/s, or 1.6 Gbit/s",), 200 * 8 / 1e3, 1.6),
        Claim(("5 billion pages times 100 KB is about 500 TB per month",), 5e9 * 100e3 / 1e12, 500),
    ),
}
