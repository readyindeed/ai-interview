"""The keyless report: model map facts and local estimates, offline (REA-36)."""

import json
from pathlib import Path

from spike.keyless_report import build_report, main, model_facts
from spike.packs import load_pack_set
from spike.targets import ALL_TARGETS, DEFAULT_TARGETS, Target

OPENAI = Target("openai", "gpt-5.4-mini")
DEEPSEEK = Target("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017")
GLM = Target("baseten", "zai-org/GLM-5.3")


def test_the_defaults_are_the_app_defaults() -> None:
    from app.config import DEFAULT_BASETEN_MODEL, Settings

    openai_default = Settings.model_fields["openai_model"].default
    assert [(t.provider, t.model) for t in DEFAULT_TARGETS] == [
        ("openai", openai_default),
        ("baseten", DEFAULT_BASETEN_MODEL),
    ]


def test_model_facts_come_from_the_local_map() -> None:
    facts = model_facts(OPENAI)
    assert facts.max_input_tokens == 272_000
    assert facts.max_output_tokens == 128_000
    # LiteLLM counts OpenAI models with its default tiktoken encoding; the app's
    # flag calls that "no fallback" for OpenAI (app.llm.adapters.litellm_common).
    assert facts.tokenizer == "tiktoken:cl100k_base"
    assert facts.default_tiktoken_encoding is True
    assert facts.app_tokenizer_fallback is False


def test_a_bundled_huggingface_tokenizer_is_no_fallback() -> None:
    facts = model_facts(DEEPSEEK)
    assert facts.tokenizer.startswith("huggingface:vocab=")
    assert facts.default_tiktoken_encoding is False
    assert facts.app_tokenizer_fallback is False


def test_a_model_without_its_own_tokenizer_falls_back() -> None:
    facts = model_facts(GLM)
    assert facts.tokenizer == "tiktoken:cl100k_base"
    assert facts.default_tiktoken_encoding is True
    assert facts.app_tokenizer_fallback is True


def test_the_report_covers_every_target_and_every_pack_of_the_defaults() -> None:
    report = build_report()
    assert report["litellm_version"] == "1.111.0"
    assert [(m["provider"], m["model"]) for m in report["models"]] == [
        (t.provider, t.model) for t in ALL_TARGETS
    ]
    for model in report["models"]:
        for key in ("max_input_tokens", "max_output_tokens", "tokenizer"):
            assert key in model
    pack_ids = [spec.id for spec in load_pack_set()]
    for target in DEFAULT_TARGETS:
        rows = [e for e in report["estimates"] if e["model"] == target.model]
        assert [row["pack"] for row in rows] == pack_ids
        assert all(row["estimated_input_tokens"] > 0 for row in rows)


def test_main_writes_numbers_only(tmp_path: Path) -> None:
    out = main(["--results-dir", str(tmp_path)])
    text = out.read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["models"]
    # No interview text: a phrase that every long pack repeats is absent.
    assert "short link" not in text
