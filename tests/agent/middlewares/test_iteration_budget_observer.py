"""IterationBudget notifies the optional model-call observer, fail-open."""

from __future__ import annotations

from typing import Any

import pytest

from agent.middlewares.iteration_budget import core as budget_core
from agent.middlewares.iteration_budget.core import IterationBudget
from evals.shared.tool_ledger import ToolCallLedger
from runtime import hooks

pytestmark = [pytest.mark.unit]


class _Mem:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], Any] = {}

    def get_state(self, session_id: str, key: Any, default: Any = None) -> Any:
        return self.data.get((session_id, str(key)), default)

    def set_state(self, session_id: str, key: Any, value: Any) -> None:
        self.data[(session_id, str(key))] = value


@pytest.fixture()
def mem(monkeypatch: pytest.MonkeyPatch) -> _Mem:
    register = _Mem()
    monkeypatch.setattr(budget_core, "state_register_mem", register)
    return register


def test_consume_notifies_the_model_observer(mem: _Mem) -> None:
    seen: list[tuple[str, int, int]] = []
    hooks.register(hooks.MODEL_CALL_OBSERVED, lambda sid, used, cap: seen.append((sid, used, cap)))
    try:
        assert IterationBudget(max_iterations=5)._consume("s1") is True
    finally:
        hooks.unregister(hooks.MODEL_CALL_OBSERVED)

    assert seen == [("s1", 1, 5)]


def test_observer_failure_never_breaks_the_budget(mem: _Mem) -> None:
    def _boom(*_args: object) -> None:
        raise RuntimeError("observer exploded")

    hooks.register(hooks.MODEL_CALL_OBSERVED, _boom)
    try:
        assert IterationBudget(max_iterations=5)._consume("s1") is True
    finally:
        hooks.unregister(hooks.MODEL_CALL_OBSERVED)


def test_ledger_counts_model_calls() -> None:
    ledger = ToolCallLedger()
    ledger.record_model("main")
    ledger.record_model("main")
    ledger.record_model("child")

    assert ledger.model_calls("main") == 2
    assert ledger.model_calls("child") == 1

    ledger.clear(["main"])

    assert ledger.model_calls("main") == 0
