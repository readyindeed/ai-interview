# Discovery fixtures (REA-77)

Model list responses for `tests/unit/test_llm_discovery.py`, written by hand in
the documented OpenAI-compatible list shape (`{"object": "list", "data": [...]}`).
No live call produced them: discovery is outbound, and no real run was made for
REA-77. `has_more` is the OpenAI list convention the client follows when a
response carries it; neither provider documents pagination for `/v1/models`
(unverified).
