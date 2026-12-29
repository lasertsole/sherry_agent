"""Structural-deadlock detection and pause_reason lifecycle.

The watchdog only emits time-based notices and the liveness sweep needs 12h of
inactivity, so a flow whose every live step is blocked/failed is invisible
until then. These tests pin the structural detector, the resume-time pause,
the auto-dispatch guard, and the explicit-action unpause paths.
"""

from __future__ import annotations

import pytest

from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools import _dispatch
from agent.tools.taskflow.tools._shared import (
    PAUSE_STRUCTURAL_DEADLOCK,
    clear_pause,
    is_structurally_deadlocked,
    tool_coroutine,
)
from agent.tools.taskflow.tools.taskflow_create import taskflow_create
from agent.tools.taskflow.tools.taskflow_dispatch import taskflow_dispatch
from agent.tools.taskflow.tools.taskflow_replan import taskflow_replan
from agent.tools.taskflow.tools.taskflow_resume import taskflow_resume
from agent.tools.taskflow.tools.taskflow_update_steps import taskflow_update_steps

pytestmark = [pytest.mark.unit]

_SESSION = "sess-deadlock"
_CHILD = "agent:main:subagent:deadlock-root"


def _step(step_id: str, status: str, **kw: object) -> dict:
    step: dict = {"step_id": step_id, "task": f"task-{step_id}", "status": status, "depends_on": []}
    step.update(kw)
    return step


# ── pure detector ───────────────────────────────────────────────────────────


def test_all_blocked_is_deadlock() -> None:
    steps = [_step("a", "blocked"), _step("b", "failed", depends_on=["a"])]
    assert is_structurally_deadlocked(steps) is True


def test_ready_step_is_not_deadlock() -> None:
    steps = [_step("a", "blocked"), _step("b", "ready")]
    assert is_structurally_deadlocked(steps) is False


def test_dispatched_step_is_not_deadlock() -> None:
    steps = [_step("a", "dispatched", child_session_key=_CHILD), _step("b", "failed")]
    assert is_structurally_deadlocked(steps) is False


def test_all_terminal_is_not_deadlock() -> None:
    """A fully done flow is a finish, not a deadlock."""
    assert is_structurally_deadlocked([_step("a", "done"), _step("b", "failed")]) is False


def test_empty_steps_is_not_deadlock() -> None:
    assert is_structurally_deadlocked([]) is False


def test_legacy_step_with_child_counts_as_dispatched() -> None:
    """A pre-DAG step carries only child_session_key, not an explicit status."""
    legacy = {"step_id": "legacy", "task": "t", "child_session_key": _CHILD}
    assert is_structurally_deadlocked([_step("a", "blocked"), legacy]) is False


# ── pause lifecycle ─────────────────────────────────────────────────────────


async def _seed(steps: list[dict]) -> None:
    out = await tool_coroutine(taskflow_create)(
        session_id=_SESSION,
        flow_id="flow-deadlock",
        description="deadlock probe",
        initial_state={"steps": steps},
    )
    assert "Error" not in out, out


async def _current_revision() -> int:
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    return flow["expected_revision"]


@pytest.mark.asyncio
async def test_resume_sets_pause_reason_on_structural_deadlock(
    isolated_db, _isolated_child_dispatch
) -> None:
    await _seed(
        [
            _step("root", "dispatched", child_session_key=_CHILD),
            _step("downstream", "blocked", depends_on=["root"]),
        ]
    )
    out = await tool_coroutine(taskflow_resume)(
        flow_id="flow-deadlock",
        child_session_key=_CHILD,
        result="failed badly",
        session_id=_SESSION,
        step_outcome="failure",
    )
    assert "Error" not in out, out
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    assert flow["state"].get("pause_reason") == PAUSE_STRUCTURAL_DEADLOCK
    assert flow["state"].get("paused_at") is not None


@pytest.mark.asyncio
async def test_paused_flow_skips_auto_dispatch(
    isolated_db, _isolated_child_dispatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parked flow must not silently start a new wave."""
    spawned: list[str] = []

    async def no_spawn(*args: object, **kwargs: object) -> str:
        spawned.append("called")
        return "agent:main:subagent:should-not-exist"

    monkeypatch.setattr(_dispatch, "dispatch_child", no_spawn)
    await _seed(
        [
            _step("root", "done"),
            _step("downstream", "blocked", depends_on=["root"]),
        ]
    )
    # State is already deadlocked but not paused: resume on an unrelated child
    # must pause it, and auto-dispatch must not fire.
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    await store_sqlite.update_flow(
        "flow-deadlock",
        flow["expected_revision"],
        session_id=_SESSION,
        state={
            "steps": [
                _step("root", "done"),
                _step("downstream", "blocked", depends_on=["root"]),
            ],
            "pause_reason": PAUSE_STRUCTURAL_DEADLOCK,
        },
    )
    from agent.tools.taskflow.tools.taskflow_resume import _auto_dispatch_ready_locked

    dispatched, failures = await _auto_dispatch_ready_locked(
        "flow-deadlock", ["downstream"], _SESSION
    )
    assert dispatched == [] and failures == []
    assert spawned == []


@pytest.mark.asyncio
async def test_replan_clears_pause_reason(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    await _seed([_step("a", "blocked"), _step("b", "failed", depends_on=["a"])])
    await store_sqlite.update_flow(
        "flow-deadlock",
        await _current_revision(),
        session_id=_SESSION,
        state={
            "steps": [_step("a", "blocked"), _step("b", "failed", depends_on=["a"])],
            "pause_reason": PAUSE_STRUCTURAL_DEADLOCK,
            "paused_at": 1.0,
        },
    )
    # Replan asks an auxiliary LLM for replacement steps; stub its seam.
    import json

    class _FakeLLM:
        async def ainvoke(self, _messages: object, **_kw: object) -> object:
            class _Response:
                content = json.dumps([{"step_id": "c", "task": "new step", "depends_on": []}])

            return _Response()

    monkeypatch.setattr("models.build_taskflow_llm", lambda **_kw: _FakeLLM())
    out = await tool_coroutine(taskflow_replan)(
        flow_id="flow-deadlock", reason="retry", session_id=_SESSION
    )
    assert "Error" not in out, out
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    assert not flow["state"].get("pause_reason")
    assert not flow["state"].get("paused_at")


@pytest.mark.asyncio
async def test_clear_pause_helper_is_idempotent() -> None:
    state = {"pause_reason": PAUSE_STRUCTURAL_DEADLOCK, "paused_at": 1.0, "steps": []}
    clear_pause(state)
    clear_pause(state)
    assert state == {"steps": []}


@pytest.mark.asyncio
async def test_dispatch_clears_pause_reason(isolated_db, _isolated_child_dispatch) -> None:
    await _seed(
        [
            _step("a", "ready"),
            _step("b", "blocked", depends_on=["a"]),
        ]
    )
    await store_sqlite.update_flow(
        "flow-deadlock",
        await _current_revision(),
        session_id=_SESSION,
        state={
            "steps": [_step("a", "ready"), _step("b", "blocked", depends_on=["a"])],
            "pause_reason": PAUSE_STRUCTURAL_DEADLOCK,
            "paused_at": 1.0,
        },
    )
    out = await tool_coroutine(taskflow_dispatch)(
        flow_id="flow-deadlock", step_ids=["a"], session_id=_SESSION
    )
    assert "Error" not in out, out
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    assert not flow["state"].get("pause_reason")


@pytest.mark.asyncio
async def test_update_steps_clears_pause_reason(isolated_db) -> None:
    await _seed([_step("a", "blocked"), _step("b", "failed", depends_on=["a"])])
    await store_sqlite.update_flow(
        "flow-deadlock",
        await _current_revision(),
        session_id=_SESSION,
        state={
            "steps": [_step("a", "blocked"), _step("b", "failed", depends_on=["a"])],
            "pause_reason": PAUSE_STRUCTURAL_DEADLOCK,
            "paused_at": 1.0,
        },
    )
    out = await tool_coroutine(taskflow_update_steps)(
        flow_id="flow-deadlock",
        steps=[_step("a", "ready"), _step("b", "blocked", depends_on=["a"])],
        auto_dispatch=False,
        session_id=_SESSION,
    )
    assert "Error" not in out, out
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    assert not flow["state"].get("pause_reason")


@pytest.mark.asyncio
async def test_sweeper_pauses_deadlocked_flow(isolated_db) -> None:
    """The sweeper catches a deadlocked flow whose updated_at is still fresh."""
    from agent.tools.subagent.registry.sweeper import _pause_deadlocked_taskflows

    await _seed([_step("a", "blocked"), _step("b", "failed", depends_on=["a"])])
    paused = await _pause_deadlocked_taskflows()
    assert paused == 1
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    assert flow["state"].get("pause_reason") == PAUSE_STRUCTURAL_DEADLOCK
    # Idempotent: a second sweep must not re-pause the same flow.
    assert await _pause_deadlocked_taskflows() == 0


@pytest.mark.asyncio
async def test_sweeper_leaves_ready_flow_alone(isolated_db) -> None:
    from agent.tools.subagent.registry.sweeper import _pause_deadlocked_taskflows

    await _seed([_step("a", "ready"), _step("b", "blocked", depends_on=["a"])])
    assert await _pause_deadlocked_taskflows() == 0
    flow = await store_sqlite.get_flow("flow-deadlock", _SESSION)
    assert flow is not None
    assert not flow["state"].get("pause_reason")
