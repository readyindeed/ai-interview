"""The per-turn-attempt tool budget (M05 D1)."""

from app.interview.tools.budget import MAX_TOOL_CALLS, MAX_TOOL_ITERATIONS, ToolBudget


def test_the_limits_are_the_approved_constants() -> None:
    assert MAX_TOOL_ITERATIONS == 3
    assert MAX_TOOL_CALLS == 5


def test_a_new_budget_starts_at_zero() -> None:
    budget = ToolBudget()
    assert (budget.iterations_used, budget.calls_used) == (0, 0)
    assert budget.tools_available is True


def test_the_fourth_iteration_is_refused() -> None:
    budget = ToolBudget()
    assert [budget.start_iteration() for _ in range(4)] == [True, True, True, False]
    assert budget.iterations_used == 3
    assert budget.tools_available is False


def test_the_sixth_call_is_refused() -> None:
    budget = ToolBudget()
    assert [budget.take_call() for _ in range(6)] == [True] * 5 + [False]
    assert budget.calls_used == 5
    assert budget.tools_available is False


def test_a_refused_call_does_not_move_the_counter_past_the_limit() -> None:
    budget = ToolBudget()
    for _ in range(20):
        budget.take_call()
        budget.start_iteration()
    assert (budget.iterations_used, budget.calls_used) == (3, 5)


def test_a_repeated_key_is_seen_once() -> None:
    budget = ToolBudget()
    assert budget.is_repeat("estimate_capacity:{}") is False
    assert budget.is_repeat("estimate_capacity:{}") is True
    assert budget.is_repeat("inspect_canvas:{}") is False


def test_budgets_are_independent() -> None:
    used = ToolBudget()
    used.start_iteration()
    used.take_call()
    used.is_repeat("k")
    fresh = ToolBudget()
    assert (fresh.iterations_used, fresh.calls_used) == (0, 0)
    assert fresh.is_repeat("k") is False
