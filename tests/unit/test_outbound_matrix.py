"""The per-provider outbound table (M07 D1, D11, A13; REA-99).

One row per V1 provider: the only host its adapter and its model discovery may
contact. The parameterized outbound tests read their cases from elsewhere
(``test_llm_litellm.py`` for the adapters, ``test_llm_discovery.py`` for discovery,
``tests/integration/test_redaction_sweep.py`` for the sentinel keys); this file
proves that each of those covers every supported provider with this host, so a
provider cannot be added (M07a: ``anthropic``, ``gemini``) without its cases.

The tests themselves run under ``no_outbound`` (M00 D13), a regression check, not
a sandbox.
"""

from urllib.parse import urlsplit

from app.llm.adapters.baseten import BASETEN_API_BASE
from app.llm.adapters.openai import OPENAI_API_BASE
from app.llm.discovery import MODEL_LIST_URLS
from app.llm.gateway import SUPPORTED_PROVIDERS
from tests.integration.test_redaction_sweep import KEY_CASES
from tests.unit.test_llm_discovery import CASES as DISCOVERY_CASES
from tests.unit.test_llm_litellm import BASETEN, OPENAI

# Provider -> (host, port). M07a adds api.anthropic.com and
# generativelanguage.googleapis.com (D1); no Google Cloud host, ever.
PROVIDER_HOSTS = {
    "openai": ("api.openai.com", 443),
    "baseten": ("inference.baseten.co", 443),
}
API_BASES = {"openai": OPENAI_API_BASE, "baseten": BASETEN_API_BASE}


def _host_port(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    assert parts.scheme == "https", url
    assert parts.hostname is not None, url
    return parts.hostname, parts.port or 443


def test_the_table_lists_exactly_the_supported_providers() -> None:
    assert set(PROVIDER_HOSTS) == set(SUPPORTED_PROVIDERS)


def test_each_adapter_calls_only_its_own_host() -> None:
    assert set(API_BASES) == set(SUPPORTED_PROVIDERS)
    for provider, base in API_BASES.items():
        assert _host_port(base) == PROVIDER_HOSTS[provider], provider


def test_each_discovery_lists_models_from_its_own_host() -> None:
    assert set(MODEL_LIST_URLS) == set(SUPPORTED_PROVIDERS)
    for provider, url in MODEL_LIST_URLS.items():
        assert _host_port(url) == PROVIDER_HOSTS[provider], provider


def test_the_adapter_outbound_cases_cover_every_provider() -> None:
    """``test_a_fake_key_call_goes_only_to_the_provider_host_443`` runs on these."""
    cases = {case.name: case.host for case in (OPENAI, BASETEN)}
    assert cases == {p: host for p, (host, _) in PROVIDER_HOSTS.items()}


def test_the_discovery_outbound_cases_cover_every_provider() -> None:
    """``test_lists_every_page_from_the_providers_host_only`` runs on these."""
    cases = {case.provider: case.host for case in DISCOVERY_CASES}
    assert cases == {p: host for p, (host, _) in PROVIDER_HOSTS.items()}


def test_the_redaction_sweep_has_sentinel_keys_for_every_provider() -> None:
    assert {case.provider for case in KEY_CASES} == set(SUPPORTED_PROVIDERS)
    for case in KEY_CASES:
        assert len(set(case.sentinels)) == 2
