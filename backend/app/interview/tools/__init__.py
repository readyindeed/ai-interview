"""The decision stage's bounded tools (M05; ARCHITECTURE §7).

Contracts first (REA-32, M05-T01): the three V1 tools, the D3 phase matrix, the
per-turn-attempt budget, the common result shape and its serializer. They are
domain contracts: no provider, framework or database type appears here
(``tests/unit/test_interview_tools_boundary.py``). The contracts are described
in ``docs/development/modules/interview.md`` §16.

| Module | Contents |
|---|---|
| ``contracts`` | ``ToolName``, ``ToolErrorCode``, ``ToolResult``, ``StagedEffects`` |
| ``specs`` | ``ToolSpec``, the strict argument models, ``parse_arguments``, ``duplicate_key`` |
| ``authorization`` | ``authorize_tool``, ``tools_for_phase``, ``screen_tool_call`` |
| ``budget`` | ``MAX_TOOL_ITERATIONS``, ``MAX_TOOL_CALLS``, ``ToolBudget`` |
| ``serialization`` | ``serialize_tool_result`` (4096-byte cap) |
| ``capacity`` | ``estimate_capacity``, the ``estimate_capacity`` tool (REA-49) |
| ``constraints`` | ``stage_constraint``, the ``add_constraint`` tool (REA-63) |
| ``canvas_inspection`` | ``inspect_canvas``, the graph analysis tool (REA-56) |
"""
