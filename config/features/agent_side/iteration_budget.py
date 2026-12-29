"""Per-turn model-call budgets (a tool-call pair costs one unit)."""

from typing import TypedDict


class IterationBudgetConfig(TypedDict):
    """Per-turn model-call budgets and their registered values.

    The counter charges one unit per model call (the AIMessage-producing
    iteration). ToolMessage results, user messages and system reminders never
    charge it, so a tool-call pair is not double-counted.
    """

    default_max_iterations: int
    main_agent_max_iterations: int
    explore_max_iterations: int
    executor_max_iterations: int


ITERATION_BUDGET: IterationBudgetConfig = {
    "default_max_iterations": 120,
    "main_agent_max_iterations": 210,
    "explore_max_iterations": 120,
    # The executor is the write-capable role: it needs more room than a plain
    # explore's 120-call ceiling, but stays below the main agent's 210 so a
    # runaway child cannot outlive its parent's turn.
    "executor_max_iterations": 150,
}
