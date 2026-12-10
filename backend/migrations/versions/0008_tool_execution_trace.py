"""debug_traces: the tool_execution kind (M05 T08)

Revision ID: 0008_tool_execution_trace
Revises: 0007_agent_tools
Create Date: 2026-12-10 12:00:00

With debug tracing on, every requested tool call gets one ``debug_traces`` row
of kind ``tool_execution``: its redacted raw arguments and the result text the
model saw (REA-85). ``0005_context`` lists the allowed kinds in the CHECK
``ck_debug_traces_kind``; this revision recreates that check with the new kind.
Approved on 2026-12-10 (REA-85), instead of editing the merged ``0007``.

Downgrade deletes the ``tool_execution`` rows (debug data only, deletable apart
from domain data) and restores the M03 list.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008_tool_execution_trace"
down_revision: str | Sequence[str] | None = "0007_agent_tools"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out here, not imported: a migration must not change when app code does.
M03_TRACE_KINDS = (
    "prompt_rendered",
    "llm_request",
    "llm_response",
    "context_assembly",
    "validation_failure",
)
TRACE_KINDS = (*M03_TRACE_KINDS, "tool_execution")
CHECK = "ck_debug_traces_kind"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.drop_constraint(CHECK, "debug_traces", type_="check")
    op.create_check_constraint(CHECK, "debug_traces", _in("kind", TRACE_KINDS))


def downgrade() -> None:
    op.execute("DELETE FROM debug_traces WHERE kind = 'tool_execution'")
    op.drop_constraint(CHECK, "debug_traces", type_="check")
    op.create_check_constraint(CHECK, "debug_traces", _in("kind", M03_TRACE_KINDS))
