"""S x S / S^3 matrices for todo work and verify lanes."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.todolist import service as todo_service
from agent.tools.todolist.registry import store_sqlite
from agent.tools.todolist.service import TodoStoreError

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = ["pending", "in_progress", "completed", "cancelled"]
TERMINAL = {"completed", "cancelled"}


def _todo(status: str, *, verify: bool) -> dict:
    todo = {"todo_id": 1, "content": "task", "status": status, "metadata": {}}
    if verify:
        todo["metadata"] = {"kind": "verify", "auto_inserted": True}
    return todo


def _work_todos(target: str) -> list[dict]:
    status = "cancelled" if target == "cancelled" else "completed"
    return [{"todo_id": 2, "content": "work", "status": status, "metadata": {}}]


def _verify_allowed(target: str) -> bool:
    if target in ("pending", "in_progress"):
        return True
    return target in ("completed", "cancelled")


async def _assert(todo: dict, target: str, *, verify: bool) -> bool:
    todos = [todo] + _work_todos(target) if verify else [todo]
    try:
        await todo_service._assert_transition_allowed(
            todo, "matrix-session", target_status=target, todos=todos
        )
    except TodoStoreError:
        return False
    return True


@pytest.fixture
def verify_seams(monkeypatch):
    monkeypatch.setattr(
        "agent.tools.todolist.verify_gate.compute_verify_checks",
        lambda _sid, _todos: {"hard_failures": []},
    )
    monkeypatch.setattr("agent.tools.plan_mode.intent_anchor.plan_drifted", lambda _sid: False)

    async def _forced(*_args, **_kwargs):
        return None

    monkeypatch.setattr("agent.tools.todolist.verify_gate.on_verify_todo_triggered", _forced)
    monkeypatch.setattr(todo_service, "_trigger_session_sweep", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(store_sqlite, "dirty_paths", lambda *_args, **_kwargs: [], raising=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(("frm", "to"), product(STATES, repeat=2))
async def test_work_lane_transition_matrix(frm, to, matrix_recorder):
    allowed = await _assert(_todo(frm, verify=False), to, verify=False)
    assert allowed
    matrix_recorder.record("TodoStatus", frm, to, lane="work", accepted=True, event="set_status")


@pytest.mark.asyncio
@pytest.mark.parametrize(("s0", "s1", "s2"), product(STATES, repeat=3))
async def test_work_lane_pair_matrix(s0, s1, s2, matrix_recorder):
    assert await _assert(_todo(s1, verify=False), s2, verify=False)
    matrix_recorder.record(
        "TodoStatus", s1, s2, previous=s0, lane="work", accepted=True, event="set_status"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("frm", "to"), product(STATES, repeat=2))
async def test_verify_lane_transition_matrix(frm, to, verify_seams, matrix_recorder):
    allowed = await _assert(_todo(frm, verify=True), to, verify=True)
    assert allowed == _verify_allowed(to)
    matrix_recorder.record("TodoStatus", frm, to, lane="verify", accepted=allowed, event="verify")


@pytest.mark.asyncio
@pytest.mark.parametrize(("s0", "s1", "s2"), product(STATES, repeat=3))
async def test_verify_lane_pair_matrix(s0, s1, s2, verify_seams, matrix_recorder):
    allowed = await _assert(_todo(s1, verify=True), s2, verify=True)
    assert allowed == _verify_allowed(s2)
    matrix_recorder.record(
        "TodoStatus", s1, s2, previous=s0, lane="verify", accepted=allowed, event="verify"
    )


@pytest.mark.parametrize("lane", ["work", "verify"])
def test_matrices_are_complete(lane, matrix_recorder):
    event = "set_status" if lane == "work" else "verify"
    matrix_recorder.assert_covered(
        "TodoStatus",
        lane=lane,
        expected_states=STATES,
        expected_transitions=list(product(STATES, repeat=2)),
        expected_pairs=list(product(STATES, repeat=3)),
        expected_events=[(frm, event, to) for frm, to in product(STATES, repeat=2)],
    )
