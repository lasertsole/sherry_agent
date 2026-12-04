"""Large todowrite-only plans must be nudged to upgrade into TaskFlow."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import ToolMessage

from agent.middlewares.delegation_pressure import core as gate_core
from agent.middlewares.delegation_pressure.core import DelegationPressureGate
from agent.tools.todolist.registry import store_sqlite as todo_store
from config.features import DELEGATION_PRESSURE

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_SESSION = "evals-swe-test-delegation-pressure-todo"

_AUTO_DISPATCH_OK = "TaskFlow steps auto-dispatched: flow_id=f1, step_ids=['s1'], revision=2"
_PLAN_ONLY = (
    "TaskFlow planned: flow_id=f1, revision=2, steps=2; todo bound: do the thing\n"
    "  auto_dispatch: disabled by config; ready steps remain for a manual dispatch"
)


class _FakeRegister:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], Any] = {}

    def get_state(self, session_id: str, key: str, default: Any = None) -> Any:
        return self.data.get((session_id, key), default)

    def set_state(self, session_id: str, key: str, value: Any) -> bool:
        self.data[(session_id, key)] = value
        return True

    def delete_state(self, session_id: str, key: str) -> bool:
        self.data.pop((session_id, key), None)
        return True


@pytest.fixture()
def gate(monkeypatch: pytest.MonkeyPatch) -> DelegationPressureGate:
    monkeypatch.setenv("SHERRY_EVAL_DELEGATION_PRESSURE", "1")
    monkeypatch.setitem(DELEGATION_PRESSURE, "plan_nudge_after", 5)
    monkeypatch.setitem(DELEGATION_PRESSURE, "todo_count_escalate_after", 7)
    monkeypatch.setitem(DELEGATION_PRESSURE, "warn_after", 2)
    monkeypatch.setitem(DELEGATION_PRESSURE, "block_after", 4)
    monkeypatch.setattr(gate_core, "state_register_mem", _FakeRegister())
    return DelegationPressureGate()


_PRESSURE_NAMES = {"read_file", "search_files", "message_search", "web", "terminal"}


def _request(name: str, **args: Any) -> SimpleNamespace:
    pressure = "count" if name in _PRESSURE_NAMES else ""
    return SimpleNamespace(
        tool_call={"name": name, "args": args, "id": f"call-{name}"},
        state={"session_id": _SESSION},
        tool=SimpleNamespace(metadata={"delegation_pressure": pressure}),
    )


async def _run(
    gate: DelegationPressureGate,
    name: str,
    *,
    content: str = "ok",
    status: str = "success",
) -> ToolMessage:
    async def handler(request):
        return ToolMessage(
            content=content,
            tool_call_id=str(request.tool_call["id"]),
            name=name,
            status=status,
        )

    return await gate.awrap_tool_call(_request(name), handler)


async def _reads(gate: DelegationPressureGate, count: int) -> None:
    for _ in range(count):
        await _run(gate, "read_file")


async def _model(gate: DelegationPressureGate) -> str | None:
    out = await gate.abefore_model({"session_id": _SESSION})
    if not out:
        return None
    return str(out["messages"][0].content)


def _state(gate: DelegationPressureGate):
    return gate._get(_SESSION)


def _available(gate: DelegationPressureGate, *, todowrite: bool, taskflow: bool) -> None:
    gate._tool_availability = (todowrite, taskflow)


def _mock_todo_count(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    monkeypatch.setattr(todo_store, "get_todos_sync", lambda session_id: [{}] * count)


@pytest.mark.asyncio
async def test_plan_nudge_still_fires_without_a_plan(gate, monkeypatch):
    monkeypatch.setitem(DELEGATION_PRESSURE, "plan_nudge_after", 2)
    _available(gate, todowrite=True, taskflow=True)
    await _reads(gate, 2)

    text = await _model(gate)

    assert text is not None and "PLANNING NUDGE" in text
    assert "todowrite" in text and 'taskflow_flow(action="plan")' in text


@pytest.mark.asyncio
async def test_seven_todo_items_inject_one_taskflow_upgrade(gate, monkeypatch):
    _mock_todo_count(monkeypatch, 7)
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")

    assert _state(gate).todo_count == 7
    assert _state(gate).todo_count_escalated is True
    text = await _model(gate)
    assert text is not None
    assert "7 items" in text
    assert 'taskflow_flow(action="plan")' in text
    assert _state(gate).todo_count_escalated is False
    assert await _model(gate) is None


@pytest.mark.asyncio
async def test_six_todo_items_do_not_trigger_the_upgrade(gate, monkeypatch):
    _mock_todo_count(monkeypatch, 6)
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")

    assert _state(gate).todo_count == 6
    assert _state(gate).todo_count_escalated is False
    assert await _model(gate) is None


@pytest.mark.asyncio
async def test_growing_todo_list_triggers_a_second_upgrade(gate, monkeypatch):
    count = {"value": 7}
    monkeypatch.setattr(todo_store, "get_todos_sync", lambda session_id: [{}] * count["value"])
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")
    first = await _model(gate)
    assert first is not None and "7 items" in first

    count["value"] = 10
    await _run(gate, "todowrite")
    second = await _model(gate)
    assert second is not None and "10 items" in second
    assert second != first


@pytest.mark.asyncio
async def test_todo_only_warn_points_to_taskflow_without_sessions_spawn(gate, monkeypatch):
    _mock_todo_count(monkeypatch, 6)
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")
    await _reads(gate, 2)

    text = await _model(gate)
    assert text is not None
    assert "todo list tracks steps but does not parallelize" in text
    assert 'taskflow_flow(action="plan")' in text
    assert "sessions_spawn" not in text


@pytest.mark.asyncio
async def test_todo_only_escalation_points_to_taskflow(gate, monkeypatch):
    _mock_todo_count(monkeypatch, 6)
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")
    await _reads(gate, 4)

    text = await _model(gate)
    assert text is not None
    assert "STOP doing all the work alone" in text
    assert 'taskflow_flow(action="plan")' in text
    assert "sessions_spawn" not in text
    assert _state(gate).escalated is True


@pytest.mark.asyncio
async def test_taskflow_dispatch_clears_the_todo_upgrade_state(gate, monkeypatch):
    _mock_todo_count(monkeypatch, 7)
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")
    assert _state(gate).todo_count_escalated is True

    await _run(gate, "taskflow_flow", content=_AUTO_DISPATCH_OK)

    state = _state(gate)
    assert state.has_taskflow is True
    assert state.has_taskflow_dispatch is True
    assert state.read_calls == 0
    assert state.warned is False
    assert state.escalated is False
    assert state.todo_count_escalated is False


@pytest.mark.asyncio
async def test_taskflow_plan_clears_a_pending_todo_upgrade(gate, monkeypatch):
    """An explicit TaskFlow plan makes a queued todo-size hint stale."""
    _mock_todo_count(monkeypatch, 7)
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")
    assert _state(gate).todo_count_escalated is True

    await _run(gate, "taskflow_flow", content=_PLAN_ONLY)

    state = _state(gate)
    assert state.has_taskflow is True
    assert state.has_taskflow_dispatch is False
    assert state.todo_count_escalated is False
    assert await _model(gate) is None


@pytest.mark.asyncio
async def test_turn_boundary_resets_todo_upgrade_fields(gate, monkeypatch):
    _mock_todo_count(monkeypatch, 7)
    _available(gate, todowrite=True, taskflow=True)

    await _run(gate, "todowrite")
    gate._after_agent_impl({"session_id": _SESSION})

    state = _state(gate)
    assert state.todo_count_escalated is False
    assert state.todo_count == 0
    assert state.has_todowrite is False
    assert state.has_taskflow is False


@pytest.mark.asyncio
async def test_no_upgrade_injection_when_taskflow_is_not_registered(gate, monkeypatch):
    _mock_todo_count(monkeypatch, 7)
    _available(gate, todowrite=True, taskflow=False)

    await _run(gate, "todowrite")
    assert _state(gate).todo_count_escalated is True

    # The latch is consumed but the message helper fail-opens.
    assert await _model(gate) is None
    assert _state(gate).todo_count_escalated is False


@pytest.mark.asyncio
async def test_todo_count_query_failure_does_not_break_todowrite(gate, monkeypatch):
    def boom(session_id: str) -> list[dict]:
        raise RuntimeError("sqlite unavailable")

    monkeypatch.setattr(todo_store, "get_todos_sync", boom)
    _available(gate, todowrite=True, taskflow=True)

    result = await _run(gate, "todowrite")

    assert result.status != "error"
    assert _state(gate).has_todowrite is True
    assert _state(gate).todo_count_escalated is False
    assert await _model(gate) is None
