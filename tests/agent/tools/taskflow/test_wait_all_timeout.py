"""DAG critical-path timeout calculation for taskflow_wait_all."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.tools.taskflow.tools._shared import compute_wait_all_timeout

pytestmark = [pytest.mark.unit]


def _cfg(monkeypatch: pytest.MonkeyPatch, *, run_timeout: float = 1800.0, max_depth: int = 2):
    monkeypatch.setattr(
        "agent.tools.subagent.config.get_config",
        lambda: SimpleNamespace(run_timeout_seconds=run_timeout, max_spawn_depth=max_depth),
    )
    monkeypatch.setattr("agent.tools.subagent.spawn.plan._DEPTH_BUDGET_MULTIPLIER", 3.0)


def _step(step_id: str, deps: list[str] | None = None, timeout: float | None = None) -> dict:
    step = {"step_id": step_id, "task": step_id, "depends_on": deps or []}
    if timeout is not None:
        step["step_timeout_seconds"] = timeout
    return step


def test_empty_steps_fall_back_to_depth_one_budget(monkeypatch):
    _cfg(monkeypatch)
    assert compute_wait_all_timeout([]) == pytest.approx(5400.0)


def test_serial_chain_sums_timeouts_and_overhead(monkeypatch):
    _cfg(monkeypatch)
    steps = [
        _step("step-1", timeout=600),
        _step("step-2", ["step-1"], timeout=600),
        _step("step-3", ["step-2"], timeout=300),
    ]
    assert compute_wait_all_timeout(steps) == pytest.approx(1590.0)


def test_diamond_uses_longest_branch_not_chain_grouping(monkeypatch):
    _cfg(monkeypatch)
    steps = [
        _step("a", timeout=600),
        _step("b", ["a"], timeout=600),
        _step("c", ["a"], timeout=1200),
        _step("d", ["b", "c"], timeout=300),
    ]
    # a=630; b=1260; c=1860; d=max(1260,1860)+330=2190
    assert compute_wait_all_timeout(steps) == pytest.approx(2190.0)


def test_parallel_independent_steps_take_max_not_sum(monkeypatch):
    _cfg(monkeypatch)
    steps = [_step("a", timeout=600), _step("b", timeout=300)]
    assert compute_wait_all_timeout(steps) == pytest.approx(630.0)


def test_missing_step_timeout_uses_depth_ladder_budget(monkeypatch):
    _cfg(monkeypatch)
    steps = [_step("step-1"), _step("step-2", ["step-1"])]
    assert compute_wait_all_timeout(steps) == pytest.approx(10860.0)


def test_depth_one_lower_bound_uses_single_level_budget(monkeypatch):
    _cfg(monkeypatch)
    steps = [_step("step-1"), _step("step-2", ["step-1"])]
    assert compute_wait_all_timeout(steps) == pytest.approx(10860.0)
    assert compute_wait_all_timeout(steps, max_depth=1) == pytest.approx(3660.0)


def test_explicit_timeout_is_clamped_between_depth_floor_and_default_ceiling(monkeypatch):
    _cfg(monkeypatch)
    from agent.tools.taskflow.tools._shared import resolve_wait_all_timeout

    steps = [_step("step-1")]
    assert resolve_wait_all_timeout(steps) == pytest.approx(5430.0)
    assert resolve_wait_all_timeout(steps, 600) == pytest.approx(1830.0)
    assert resolve_wait_all_timeout(steps, 2000) == pytest.approx(2000.0)
    assert resolve_wait_all_timeout(steps, 99999) == pytest.approx(5430.0)


def test_merged_taskflow_hides_and_ignores_wait_all_timeout_override():
    from agent.tools.taskflow.tools.taskflow_merged import TaskflowInput, TaskflowTool

    properties = TaskflowInput.model_json_schema()["properties"]
    assert "timeout_seconds" not in properties

    tool = TaskflowTool()
    payload, error = tool._resolve(
        "wait_all",
        "session-merged-timeout",
        {"flow_id": "flow-1", "timeout_seconds": 600, "poll_interval_seconds": 0.5},
    )

    assert error is None
    assert payload["flow_id"] == "flow-1"
    assert "timeout_seconds" not in payload
    assert payload["poll_interval_seconds"] == 0.5


def test_dynamic_default_is_used_when_timeout_is_omitted(isolated_db, monkeypatch):
    import asyncio
    import importlib

    from agent.tools.taskflow.tools._shared import tool_coroutine

    wait_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_wait_all")
    from agent.tools.taskflow.config import StepStatus
    from agent.tools.taskflow.registry import store_sqlite

    class _Run:
        child_session_key = "child-1"
        live = True
        delivery = None

    monkeypatch.setattr(wait_mod, "get_run_by_child_session_key", lambda _key: _Run())
    monkeypatch.setattr(wait_mod, "is_live_unended_run", lambda _run: True)
    captured: list[list[dict]] = []

    def fake_compute(steps):
        captured.append(steps)
        return 0.02

    monkeypatch.setattr("agent.tools.taskflow.tools._shared.compute_wait_all_timeout", fake_compute)

    async def go():
        await store_sqlite.create_flow(
            "flow-auto-timeout",
            {
                "description": "auto timeout",
                "steps": [
                    {
                        "step_id": "step-1",
                        "task": "wait",
                        "depends_on": [],
                        "status": StepStatus.DISPATCHED.value,
                        "child_session_key": "child-1",
                    }
                ],
                "results": [],
            },
            session_id="sess-auto-timeout",
        )
        return await tool_coroutine(wait_mod.taskflow_wait_all)(
            "flow-auto-timeout",
            poll_interval_seconds=0.01,
            session_id="sess-auto-timeout",
        )

    out = asyncio.run(go())
    assert "timeout" in out.lower()
    assert captured and captured[0][0]["step_id"] == "step-1"
