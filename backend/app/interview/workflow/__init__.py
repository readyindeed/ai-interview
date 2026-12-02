"""The M02 decision-first turn workflow (D8, D10): context, prompts, the turn graph.

LangGraph and LangChain objects stay inside this package and ``app.llm``; the
domain rules in ``app.interview.domain`` import neither.

**LangSmith stays off (M00 D10, D14).** langchain-core brings ``langsmith``,
which traces when the environment says so. Before anything here imports
LangChain, the D10 offline environment is applied (it sets the tracing
variables to ``false`` and removes the LangSmith API keys). Then tracing is
turned off in code: LangSmith reads ``LANGSMITH_TRACING_V2`` before the
``LANGCHAIN_TRACING_V2`` that D10 sets, and its global switch wins over every
variable. ``tests/unit/test_workflow_offline.py`` sets all of them to ``true``.
"""

from app.llm.gateway import prepare_offline_environment

prepare_offline_environment()

import langsmith  # noqa: E402  # only after the offline environment is set

langsmith.configure(enabled=False)
