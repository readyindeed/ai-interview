"""Import boundary of the AI port (Architecture §§2-3, REA-9).

Code outside ``app.llm`` may import only ``app.llm.contracts``, ``errors``,
``ports`` and ``gateway``: never an adapter implementation (such as
``app.llm.fake``) and never a provider SDK. LangChain core and LangGraph are
not listed as a whole: the M02 workflow uses them outside ``app.llm``, and that
boundary is decided there. Only their chat-model entry points are forbidden.

Limit: this is a static scan of ``import`` statements. Dynamic imports
(``importlib.import_module``, ``__import__``) are not seen; code review covers them.
"""

import ast
from pathlib import Path

import pytest

import app

APP_ROOT = Path(app.__file__).parent
LLM_PACKAGE = "app.llm"
PUBLIC_LLM_MODULES = frozenset({"contracts", "errors", "ports", "gateway"})
PROVIDER_SDK_ROOTS = frozenset(
    {
        "litellm",
        "openai",
        "anthropic",
        "google.genai",
        "google.generativeai",
        "baseten",
        "langchain_litellm",
        "langchain_openai",
        "langchain_anthropic",
        "langchain_google_genai",
        "langchain.chat_models",
        "langchain_community.chat_models",
    }
)


def _module_name(path: Path) -> str:
    parts = path.relative_to(APP_ROOT.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _resolve_relative(module: str, package: str, level: int) -> str:
    base = package.split(".")
    if level > 1:
        base = base[: -(level - 1)]
    return ".".join([*base, module] if module else base)


def _imported_names(source: str, module_name: str, is_package: bool) -> list[str]:
    """Every fully qualified name a module imports, ``from x import y`` as ``x.y``."""
    package = module_name if is_package else module_name.rpartition(".")[0]
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = _resolve_relative(base, package, node.level)
            names.extend(f"{base}.{alias.name}" for alias in node.names)
    return names


def _is_within(name: str, root: str) -> bool:
    return name == root or name.startswith(f"{root}.")


def boundary_violations(source: str, module_name: str, is_package: bool = False) -> list[str]:
    if _is_within(module_name, LLM_PACKAGE):
        return []  # adapters live inside app.llm and may import anything there
    violations = []
    for name in _imported_names(source, module_name, is_package):
        if _is_within(name, LLM_PACKAGE):
            rest = name.removeprefix(LLM_PACKAGE).lstrip(".")
            if rest.split(".")[0] not in PUBLIC_LLM_MODULES:
                violations.append(name)
        elif any(_is_within(name, sdk) for sdk in PROVIDER_SDK_ROOTS):
            violations.append(name)
    return violations


@pytest.mark.parametrize(
    "source",
    [
        "from app.llm.contracts import ChatMessage, LlmRequest, LlmResult",
        "from app.llm.errors import LlmError",
        "from app.llm.ports import LlmAdapter",
        "from app.llm.gateway import LlmGateway",
        "import app.llm.gateway",
        "from app.llm import contracts, gateway",
        "from ..llm import gateway",
        "from ..llm.errors import LlmError",
        "import langgraph.graph",
        "from pydantic import BaseModel",
    ],
)
def test_allowed_imports(source: str) -> None:
    assert boundary_violations(source, "app.interview.engine") == []


@pytest.mark.parametrize(
    "source",
    [
        "from app.llm.fake import FakeLlmAdapter",
        "import app.llm.fake",
        "from app.llm import fake",
        "from app.llm import LlmGateway",
        "from app.llm.litellm_adapter import LiteLlmAdapter",
        "from ..llm import fake",
        "from ..llm.fake import FakeLlmAdapter",
        "import litellm",
        "from litellm import acompletion",
        "from openai import AsyncOpenAI",
        "from google.genai import types",
        "from langchain_litellm import ChatLiteLLM",
        "from langchain.chat_models import init_chat_model",
        "from langchain_community.chat_models import ChatLiteLLM",
        "def f() -> None:\n    from app.llm.fake import FakeLlmAdapter",
    ],
)
def test_forbidden_imports(source: str) -> None:
    assert boundary_violations(source, "app.interview.engine") != []


def test_relative_imports_resolve_from_a_package_init() -> None:
    assert boundary_violations("from .llm import fake", "app", is_package=True) == ["app.llm.fake"]
    assert boundary_violations("from .llm import gateway", "app", is_package=True) == []


def test_code_inside_app_llm_is_not_restricted() -> None:
    assert boundary_violations("from app.llm.fake import FakeLlmAdapter", "app.llm.gateway") == []
    assert boundary_violations("import litellm", "app.llm.litellm_adapter") == []


def test_app_code_respects_the_llm_boundary() -> None:
    files = sorted(APP_ROOT.rglob("*.py"))
    assert any(path.parent.name == "llm" for path in files)  # the scan really sees the package
    violations = {
        str(path.relative_to(APP_ROOT.parent)): found
        for path in files
        if (
            found := boundary_violations(
                path.read_text(encoding="utf-8"),
                _module_name(path),
                is_package=path.name == "__init__.py",
            )
        )
    }
    assert violations == {}
