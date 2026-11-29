"""The candidate list: DeepSeek and GLM models on the Baseten Model API."""

from spike.candidates import CANDIDATES, active_candidates

# Planned deprecations from https://docs.baseten.co/inference/model-apis/deprecation.md
# (read on 2026-11-29): inactive after 2026-12-18 17:00 PT.
DEPRECATING = {
    "deepseek-ai/DeepSeek-V4-Flash-0731",
    "deepseek-ai/DeepSeek-V4.1-Flash",
    "deepseek-ai/DeepSeek-V4.1-Flash-Fast",
    "zai-org/GLM-5.2-Fast",
}


def test_only_deepseek_and_glm_families() -> None:
    assert CANDIDATES
    for c in CANDIDATES:
        assert c.slug.startswith(("deepseek-ai/DeepSeek-", "zai-org/GLM-")), c.slug


def test_litellm_model_string_is_baseten_prefixed() -> None:
    for c in CANDIDATES:
        assert c.litellm_model == f"baseten/{c.slug}"


def test_no_moving_aliases() -> None:
    # LiteLLM's *-latest aliases change target without notice; a session must
    # never silently change model (AGENTS.md §4).
    assert not [c for c in CANDIDATES if "latest" in c.slug]


def test_slugs_are_unique() -> None:
    slugs = [c.slug for c in CANDIDATES]
    assert len(slugs) == len(set(slugs))


def test_deprecations_are_recorded() -> None:
    marked = {c.slug for c in CANDIDATES if c.deprecation is not None}
    assert marked == DEPRECATING
    for c in CANDIDATES:
        if c.deprecation is not None:
            assert c.deprecation.inactive_after == "2026-12-18T17:00-08:00"
            assert c.deprecation.replacement in {x.slug for x in CANDIDATES}


def test_active_candidates_exclude_deprecating_models() -> None:
    active = {c.slug for c in active_candidates()}
    assert active
    assert not active & DEPRECATING
    assert active | DEPRECATING == {c.slug for c in CANDIDATES}
