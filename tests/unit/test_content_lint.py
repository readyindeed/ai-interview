"""Content lint over every scenario (REA-154). Keyless and deterministic.

Schema tests prove that a scenario's files are valid. These rules catch content
that is valid but would make a poor interview. The rules live in
``tests/content_lint.py``; each is first tested on small hand-made inputs, then
run over the whole catalog.

1. **Required items have a criterion.** Every phase with a required checklist
   item has a rubric criterion in the same phase. Problem Introduction is exempt:
   it has no criterion by design (M06 A21). Checklist items and criteria have no
   item-level link in the content format, so the rule is per phase.
2. **Labels name topics, not one technology.** A checklist label never names a
   product (Redis, Kafka, ...). A technique (a trie, a CDN, ...) may appear only
   as an example ("such as", "for example") or beside an alternative ("X or Y").
3. **Checked numbers in ``knowledge.md`` agree.** ``KNOWLEDGE_CLAIMS`` lists the
   numbers we chose to check: the quoted phrases must be in the file and the
   stated value must match the arithmetic within ``TOLERANCE`` (the text says
   "about").
"""

import pytest

from app.content.loader import Scenario, load_catalog
from app.content.schemas import INTERVIEW_PHASES
from tests.content_lint import (
    KNOWLEDGE_CLAIMS,
    TOLERANCE,
    Claim,
    claim_errors,
    phases_missing_a_criterion,
    prescriptive_labels,
)

CATALOG = load_catalog()
SCENARIOS = sorted(s.meta.id for s in CATALOG.all())


def _scenario(scenario_id: str) -> Scenario:
    scenario = CATALOG.get(scenario_id)
    assert scenario is not None
    return scenario


# --- Rule 1: a criterion for every phase with a required item ----------------------------


def test_a_phase_with_a_required_item_and_no_criterion_is_reported() -> None:
    required = {
        "problem_introduction": ["restates-the-problem"],
        "requirements_clarification": ["core-functions"],
        "capacity_estimation": ["write-rate"],
    }
    assert phases_missing_a_criterion(required, {"requirements_clarification"}) == [
        "capacity_estimation"
    ]


def test_problem_introduction_needs_no_criterion() -> None:
    # M06 A21: the phase gets no score.
    assert (
        phases_missing_a_criterion({"problem_introduction": ["restates-the-problem"]}, set()) == []
    )


def test_a_phase_with_only_optional_items_needs_no_criterion() -> None:
    assert phases_missing_a_criterion({"deep_dive": []}, set()) == []


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_every_required_item_has_a_criterion_in_its_phase(scenario_id: str) -> None:
    scenario = _scenario(scenario_id)
    required = {
        phase: list(scenario.meta.phases.for_phase(phase).required_ids)
        for phase in INTERVIEW_PHASES
    }
    phases = {criterion.phase for criterion in scenario.rubric.criteria}
    assert phases_missing_a_criterion(required, phases) == []


# --- Rule 2: labels name topics ----------------------------------------------------------


@pytest.mark.parametrize(
    "label",
    [
        "Uses Redis for the redirect path",
        "Chooses a store, such as Cassandra or a relational database",
        "Puts events on kafka",
        "Uses a trie for prefix lookups",
        "Delivers video from a CDN",
        "Uses a token bucket per client",
    ],
)
def test_a_product_or_a_lone_technique_is_reported(label: str) -> None:
    assert prescriptive_labels([label]) == [label]


@pytest.mark.parametrize(
    "label",
    [
        "Chooses a structure for fast prefix lookups, such as a trie or a table of prefixes",
        "Delivers video from a CDN or edge caches close to viewers",
        "Uses caching for popular prefixes, on the server, a CDN or the client",
        "Chooses how clients receive messages, for example a WebSocket",
        "Uses caching for the read-heavy redirect path",
        # A word that only contains a term is not the term.
        "Explains the dashboard and the strie of events",
    ],
)
def test_a_topic_an_example_or_an_alternative_is_allowed(label: str) -> None:
    assert prescriptive_labels([label]) == []


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_checklist_labels_name_topics_not_one_technology(scenario_id: str) -> None:
    meta = _scenario(scenario_id).meta
    labels = [
        item.label for phase in INTERVIEW_PHASES for item in meta.phases.for_phase(phase).checklist
    ]
    assert prescriptive_labels(labels) == []


# --- Rule 3: the checked numbers in knowledge.md -----------------------------------------


TEXT = """- Example: 10 million new links per day is about 115 writes per second on
  average; peaks can be several times higher."""


def test_a_claim_that_holds_has_no_error() -> None:
    claim = Claim(
        ("10 million new links per day", "about 115 writes per second"), 10e6 / 86_400, 115
    )
    assert claim_errors(TEXT, claim) == []


def test_a_phrase_split_over_two_lines_is_found() -> None:
    claim = Claim(("115 writes per second on average",), 10e6 / 86_400, 115)
    assert claim_errors(TEXT, claim) == []


def test_a_missing_phrase_is_reported() -> None:
    claim = Claim(("20 million new links per day",), 20e6 / 86_400, 230)
    assert claim_errors(TEXT, claim) == ["phrase not found: '20 million new links per day'"]


def test_a_wrong_number_is_reported() -> None:
    claim = Claim(("about 115 writes per second",), 10e6 / 86_400, 1_150)
    (error,) = claim_errors(TEXT, claim)
    assert error.startswith("stated 1150 but the arithmetic gives 115.7")


def test_a_stated_range_holds_when_the_value_is_inside_it() -> None:
    assert (
        claim_errors("1,000 to 1,500 posts", Claim(("1,000 to 1,500",), 1_157, (1_000, 1_500)))
        == []
    )
    (error,) = claim_errors(
        "1,000 to 1,500 posts", Claim(("1,000 to 1,500",), 3_000, (1_000, 1_500))
    )
    assert "1000 to 1500" in error


def test_the_tolerance_covers_rounding_only() -> None:
    assert TOLERANCE <= 0.2


def test_every_scenario_has_checked_numbers() -> None:
    assert sorted(KNOWLEDGE_CLAIMS) == SCENARIOS
    assert all(len(claims) >= 2 for claims in KNOWLEDGE_CLAIMS.values())


@pytest.mark.parametrize(
    ("scenario_id", "claim"),
    [(sid, claim) for sid, claims in sorted(KNOWLEDGE_CLAIMS.items()) for claim in claims],
    ids=lambda value: value if isinstance(value, str) else value.phrases[0],
)
def test_the_checked_numbers_in_knowledge_agree(scenario_id: str, claim: Claim) -> None:
    assert claim_errors(_scenario(scenario_id).knowledge_markdown, claim) == []
