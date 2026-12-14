"""Capability records, the A1 reading of LiteLLM's map and eligibility (M07 D4, D5, A1).

No LiteLLM import here: the readings take the map entry as a plain mapping, so
the rules are tested without the library.
"""

from pathlib import Path
from typing import Any

import pytest

from app.llm.capabilities import (
    CAPABILITIES,
    CAPABILITIES_DIR,
    CapabilityFileError,
    CapabilityRegistry,
    check_eligibility,
    default_capability_registry,
    litellm_reading,
    load_capability_registry,
    required_for_profile,
    required_for_task,
    resolve_capabilities,
)
from app.llm.capabilities.records import CapabilityRecord
from app.llm.contracts import ModelCapabilities

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALLED = "1.111.0"

# --- The A1 mapping table ------------------------------------------------------------------

MAP_KEYS = {
    "structured_output": "supports_response_schema",
    "tool_calling": "supports_function_calling",
    "parallel_tool_calls": "supports_parallel_function_calling",
    "streaming": "supports_native_streaming",
}


@pytest.mark.parametrize("capability", sorted(MAP_KEYS))
@pytest.mark.parametrize(
    ("value", "status", "warns"),
    [
        (True, "unverified", False),  # the map says yes
        (False, "unknown", True),  # the map says no: not refused, a warning
        (None, "unknown", False),  # the map says nothing
        ("yes", "unknown", False),  # not a boolean: says nothing
    ],
    ids=["yes", "no", "nothing", "not-a-bool"],
)
def test_the_a1_table_for_each_map_flag(
    capability: str, value: object, status: str, warns: bool
) -> None:
    status_read, warning = litellm_reading({MAP_KEYS[capability]: value}, capability)  # type: ignore[arg-type]
    assert status_read == status
    assert (warning is not None) == warns
    if warning is not None:
        assert "LiteLLM" in warning


@pytest.mark.parametrize("capability", CAPABILITIES)
def test_a_model_the_map_does_not_know_is_unknown(capability: str) -> None:
    assert litellm_reading(None, capability) == ("unknown", None)  # type: ignore[arg-type]


@pytest.mark.parametrize("capability", ["tools_with_structured_output", "streaming_usage"])
def test_capabilities_the_map_never_names_are_unknown(capability: str) -> None:
    full = {key: True for key in MAP_KEYS.values()}
    assert litellm_reading(full, capability) == ("unknown", None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("info", "status"),
    [
        ({"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}, "unverified"),
        ({"input_cost_per_token": 1e-6}, "unknown"),
        ({"input_cost_per_token": None, "output_cost_per_token": 2e-6}, "unknown"),
        ({}, "unknown"),
    ],
)
def test_cost_known_needs_both_prices(info: dict[str, Any], status: str) -> None:
    assert litellm_reading(info, "cost_known") == (status, None)


def test_no_litellm_reading_is_ever_known_incompatible_or_verified() -> None:
    """Only a provider API gives ``known_incompatible``, only a smoke run ``verified``."""
    for value in (True, False, None):
        for capability in CAPABILITIES:
            status, _ = litellm_reading({key: value for key in MAP_KEYS.values()}, capability)
            assert status in {"unverified", "unknown"}


# --- Records -------------------------------------------------------------------------------


def _record(**overrides: Any) -> dict[str, Any]:
    record = {
        "provider": "openai",
        "model_id": "m1",
        "litellm_model": "openai/m1",
        "capability": "structured_output",
        "status": "unverified",
        "source": "experiment",
        "evidence_ref": "docs/development/experiments/M02-decision-first.md",
        "litellm_version": INSTALLED,
        "app_version": "0.1.0",
        "checked_at": "2026-12-03",
    }
    record.update(overrides)
    return record


def _write(directory: Path, provider: str, body: str) -> None:
    (directory / f"{provider}.yaml").write_text(body, encoding="utf-8")


def _yaml_file(records: list[dict[str, Any]], *, schema_version: int = 1) -> str:
    import yaml

    return yaml.safe_dump({"schema_version": schema_version, "records": records})


def _registry(tmp_path: Path, records: list[dict[str, Any]]) -> CapabilityRegistry:
    _write(tmp_path, "openai", _yaml_file(records))
    return load_capability_registry(tmp_path)


def test_the_repository_files_load() -> None:
    registry = load_capability_registry(CAPABILITIES_DIR)
    assert set(registry.providers()) == {"openai", "baseten"}
    assert default_capability_registry() is default_capability_registry()


def _assert_record_evidence(record: CapabilityRecord, root: Path) -> None:
    assert (root / record.evidence_ref).is_file(), record.evidence_ref
    if record.status != "verified":
        return
    assert record.source == "smoke_test"
    assert record.evidence_ref == f"docs/development/experiments/M07-smoke-{record.provider}.md", (
        "smoke document mismatch"
    )
    text = (root / record.evidence_ref).read_text(encoding="utf-8")
    lines = text.splitlines()
    for field, value in {
        "Status": "recorded",
        "Provider": record.provider,
        "Model": record.model_id,
        "LiteLLM version": record.litellm_version,
        "App version": record.app_version,
        "Checked at": str(record.checked_at),
    }.items():
        assert f"{field}: {value}" in lines, f"{record.evidence_ref}: {field} mismatch"
    assert any(line.startswith(f"| {record.capability} | verified | ") for line in lines)


def test_the_repository_records_have_matching_evidence() -> None:
    """REA-104: experiments stay unverified; smoke evidence may verify a capability."""
    registry = load_capability_registry(CAPABILITIES_DIR)
    records = registry.all_records()
    assert records
    for record in records:
        if record.source == "experiment":
            assert record.status in {"unverified", "unknown"}
        _assert_record_evidence(record, REPO_ROOT)


def test_verified_record_cannot_reference_a_different_smoke_document(tmp_path: Path) -> None:
    evidence = tmp_path / "other.md"
    evidence.write_text("An unrelated experiment", encoding="utf-8")
    record = CapabilityRecord.model_validate(
        _record(status="verified", source="smoke_test", evidence_ref="other.md")
    )
    with pytest.raises(AssertionError, match="smoke"):
        _assert_record_evidence(record, tmp_path)


def test_verified_record_requires_an_existing_evidence_file(tmp_path: Path) -> None:
    record = CapabilityRecord.model_validate(
        _record(status="verified", source="smoke_test", evidence_ref="missing.md")
    )
    with pytest.raises(AssertionError, match=r"missing\.md"):
        _assert_record_evidence(record, tmp_path)


def _smoke_evidence(record: CapabilityRecord) -> str:
    return (
        "Status: recorded\n"
        f"Provider: {record.provider}\nModel: {record.model_id}\n"
        f"LiteLLM version: {record.litellm_version}\nApp version: {record.app_version}\n"
        f"Checked at: {record.checked_at}\n"
        f"| {record.capability} | verified | Observed in this run |\n"
    )


@pytest.mark.parametrize(
    "field",
    [
        "Provider",
        "Model",
        "LiteLLM version",
        "App version",
        "Checked at",
        "Status",
        "capability",
        None,
    ],
)
def test_verified_record_must_match_the_smoke_metadata(tmp_path: Path, field: str | None) -> None:
    ref = "docs/development/experiments/M07-smoke-openai.md"
    record = CapabilityRecord.model_validate(
        _record(status="verified", source="smoke_test", evidence_ref=ref)
    )
    text = _smoke_evidence(record)
    if field == "capability":
        text = text.replace("| structured_output | verified |", "| streaming | verified |")
    elif field is not None:
        text = "\n".join(line for line in text.splitlines() if not line.startswith(f"{field}:"))
    path = tmp_path / ref
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    if field is None:
        _assert_record_evidence(record, tmp_path)
    else:
        with pytest.raises(AssertionError):
            _assert_record_evidence(record, tmp_path)


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        (_yaml_file([_record(extra="x")]), "extra"),
        (_yaml_file([_record()], schema_version=2), "schema_version"),
        (_yaml_file([_record(status="verified")]), "smoke_test"),
        (_yaml_file([_record(provider="baseten")]), "provider"),
        (_yaml_file([_record(), _record()]), "duplicate"),
        (_yaml_file([_record(capability="telepathy")]), "capability"),
        (_yaml_file([_record(source="a_blog")]), "source"),
        ("schema_version: [", "YAML"),
    ],
    ids=[
        "extra-field",
        "schema-version",
        "verified-without-smoke",
        "wrong-provider",
        "duplicate",
        "unknown-capability",
        "unknown-source",
        "broken-yaml",
    ],
)
def test_an_invalid_file_is_refused_with_its_name(tmp_path: Path, body: str, fragment: str) -> None:
    _write(tmp_path, "openai", body)
    with pytest.raises(CapabilityFileError) as raised:
        load_capability_registry(tmp_path)
    assert "openai.yaml" in str(raised.value)
    assert fragment.lower() in str(raised.value).lower()


def test_a_file_for_an_unknown_provider_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, "openrouter", _yaml_file([]))
    with pytest.raises(CapabilityFileError, match="openrouter"):
        load_capability_registry(tmp_path)


# --- Resolution: records over the map --------------------------------------------------------


def test_no_data_at_all_is_unknown_and_not_incompatible(tmp_path: Path) -> None:
    capabilities = resolve_capabilities(
        "openai", "m1", None, _registry(tmp_path, []), litellm_version=INSTALLED
    )
    assert {capabilities.status(c) for c in CAPABILITIES} == {"unknown"}
    assert capabilities.warnings == ()
    for profile in ("fast", "balanced", "quality"):
        verdict = check_eligibility(capabilities, required_for_profile(profile))
        assert verdict.verdict == "eligible_with_warnings"


def test_a_record_wins_over_the_map(tmp_path: Path) -> None:
    registry = _registry(
        tmp_path,
        [_record(capability="streaming", status="known_incompatible", source="provider_api")],
    )
    capabilities = resolve_capabilities(
        "openai", "m1", {"supports_native_streaming": True}, registry, litellm_version=INSTALLED
    )
    assert capabilities.streaming == "known_incompatible"


def test_a_record_of_another_model_does_not_apply(tmp_path: Path) -> None:
    registry = _registry(tmp_path, [_record(model_id="other", litellm_model="openai/other")])
    capabilities = resolve_capabilities("openai", "m1", None, registry, litellm_version=INSTALLED)
    assert capabilities.structured_output == "unknown"


def test_verified_on_the_installed_litellm_stays_verified(tmp_path: Path) -> None:
    registry = _registry(tmp_path, [_record(status="verified", source="smoke_test")])
    capabilities = resolve_capabilities("openai", "m1", None, registry, litellm_version=INSTALLED)
    assert capabilities.structured_output == "verified"
    assert capabilities.warnings == ()


def test_verified_on_another_litellm_is_shown_unverified_with_a_warning(tmp_path: Path) -> None:
    registry = _registry(
        tmp_path, [_record(status="verified", source="smoke_test", litellm_version="1.100.0")]
    )
    capabilities = resolve_capabilities("openai", "m1", None, registry, litellm_version=INSTALLED)
    assert capabilities.structured_output == "unverified"
    assert any("verified on LiteLLM 1.100.0" in w for w in capabilities.warnings)


def test_the_map_saying_no_gives_a_warning_in_the_result(tmp_path: Path) -> None:
    capabilities = resolve_capabilities(
        "openai",
        "m1",
        {"supports_response_schema": False},
        _registry(tmp_path, []),
        litellm_version=INSTALLED,
    )
    assert capabilities.structured_output == "unknown"
    assert len(capabilities.warnings) == 1


# --- Eligibility (D5) --------------------------------------------------------------------------


def test_required_capabilities_per_task_and_profile() -> None:
    assert required_for_task("decision", tools=False) == ("structured_output",)
    assert set(required_for_task("decision", tools=True)) == {
        "tool_calling",
        "structured_output",
        "tools_with_structured_output",
    }
    assert required_for_task("summary", tools=False) == ("structured_output",)
    assert required_for_task("response", tools=False) == ("streaming",)
    assert required_for_task("baseline_response", tools=False) == ("streaming",)
    for task in ("report_criterion_eval", "report_synthesis", "report_single_pass_eval"):
        assert required_for_task(task, tools=False) == ("structured_output",)
    assert set(required_for_profile("fast")) == {
        "tool_calling",
        "structured_output",
        "tools_with_structured_output",
    }
    assert required_for_profile("balanced") == ("streaming",)
    assert required_for_profile("quality") == ("structured_output",)


def test_eligibility_verdicts() -> None:
    verified = ModelCapabilities(
        **{c: "verified" for c in CAPABILITIES}  # type: ignore[arg-type]
    )
    assert check_eligibility(verified, ("structured_output",)).verdict == "eligible"
    unverified = verified.model_copy(update={"structured_output": "unverified"})
    result = check_eligibility(unverified, ("structured_output",))
    assert result.verdict == "eligible_with_warnings"
    assert result.uncertain == ("structured_output",)
    broken = verified.model_copy(update={"streaming": "known_incompatible"})
    result = check_eligibility(broken, ("streaming",))
    assert result.verdict == "incompatible"
    assert result.incompatible == ("streaming",)


def test_optional_capabilities_never_block() -> None:
    """``parallel_tool_calls``, ``streaming_usage`` and ``cost_known`` are not required (D5, A1)."""
    capabilities = ModelCapabilities(
        **{c: "verified" for c in CAPABILITIES}  # type: ignore[arg-type]
    ).model_copy(
        update={
            "parallel_tool_calls": "known_incompatible",
            "streaming_usage": "known_incompatible",
            "cost_known": "known_incompatible",
        }
    )
    for profile in ("fast", "balanced", "quality"):
        assert check_eligibility(capabilities, required_for_profile(profile)).verdict == "eligible"


# --- Startup ---------------------------------------------------------------------------------


async def test_an_invalid_capability_file_stops_startup(tmp_path: Path) -> None:
    import structlog

    from app.config import Settings
    from app.factory import create_app
    from app.readiness import ReadinessResult
    from tests.conftest import SENTINEL_DATABASE_URL, serve

    async def ready() -> ReadinessResult:
        return ReadinessResult(ready=True)

    _write(tmp_path, "openai", _yaml_file([_record(extra="x")]))
    # ``create_app`` configures logging with cached loggers; put the test
    # configuration back, so later tests' ``capture_logs`` still sees every logger.
    saved = structlog.get_config()
    try:
        app = create_app(
            Settings(database_url=SENTINEL_DATABASE_URL),
            readiness_check=ready,
            capabilities_dir=tmp_path,
        )
        with pytest.raises(CapabilityFileError, match=r"openai\.yaml"):
            async with serve(app):
                pass
    finally:
        structlog.configure(**saved)
