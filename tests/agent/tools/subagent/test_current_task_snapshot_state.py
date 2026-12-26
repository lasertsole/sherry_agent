"""Current-task state snapshot persistence/cleanup (all subagent spawns)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent.tools.subagent.spawn import lifecycle as spawn_lifecycle
from runtime import StateKey

pytestmark = [pytest.mark.unit]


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
def registers(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeRegister, _FakeRegister]:
    import runtime

    mem, db = _FakeRegister(), _FakeRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    monkeypatch.setattr(runtime, "state_register_db", db)
    return mem, db


def _run(
    run_id: str,
    *,
    session: str = "agent:main:subagent:snapshot",
    flow_id: str | None = None,
    step_id: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        run_id=run_id,
        child_session_key=session,
        flow_id=flow_id,
        step_id=step_id,
    )


def test_store_current_task_dual_writes_exact_payload(registers):
    mem, db = registers
    task = "TASK HEAD\n## Modification Boundary\n- src/a.py"
    run = _run("run-2", flow_id="flow-1", step_id="step-2")

    spawn_lifecycle._store_current_task(run, task)

    key = (run.child_session_key, StateKey.SUBAGENT_CURRENT_TASK)
    for register in (mem, db):
        payload = register.data[key]
        assert payload["run_id"] == "run-2"
        assert payload["flow_id"] == "flow-1"
        assert payload["step_id"] == "step-2"
        assert payload["task_text"] == task
        assert payload["chars"] == len(task)
        assert isinstance(payload["created_at"], float)


def test_store_current_task_allows_non_taskflow_empty_flow_and_step(registers):
    mem, _db = registers
    run = _run("plain-run")

    spawn_lifecycle._store_current_task(run, "DIRECT TASK")

    payload = mem.data[(run.child_session_key, StateKey.SUBAGENT_CURRENT_TASK)]
    assert payload["run_id"] == "plain-run"
    assert payload["flow_id"] == ""
    assert payload["step_id"] == ""


def test_clear_current_task_is_run_id_guarded(registers):
    mem, db = registers
    old_run = _run("run-2")
    new_run = _run("run-3")
    spawn_lifecycle._store_current_task(old_run, "OLD TASK")
    spawn_lifecycle._store_current_task(new_run, "NEW TASK")

    spawn_lifecycle._clear_current_task(old_run)

    key = (old_run.child_session_key, StateKey.SUBAGENT_CURRENT_TASK)
    assert mem.data[key]["run_id"] == "run-3"
    assert db.data[key]["run_id"] == "run-3"

    spawn_lifecycle._clear_current_task(new_run)

    assert key not in mem.data
    assert key not in db.data
