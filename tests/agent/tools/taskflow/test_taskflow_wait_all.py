"""Behavior tests for taskflow_wait_all (whole-flow bounded wait).

The tool waits for the WHOLE flow to stop: it follows auto-dispatched downstream
waves and retry replacements until no dispatched steps remain, the flow is
terminal, or the deadline elapses. Targets are still only the child sessions
recorded on the flow's dispatched steps: it wakes on a keyed terminal-transition
notification for those keys and keeps the caller's poll interval as the bounded
fallback. Every test monkeypatches the tool module's registry seam
(``get_run_by_child_session_key`` / ``is_live_unended_run``) with in-memory
fakes -- the real subagent registry is never touched -- and passes a tiny poll
interval, so no test sleeps for real wall-clock time unless it is proving the
event path.

Coverage:
(a) no dispatched steps -> immediate, with the status counts + next-action report
    (an all-blocked decision-root flow is diagnosed, not a bare no-op)
(b) a dispatched step whose run is None -> settled, no AttributeError
(c) all runs not-live -> immediate settled report
(d) one live run -> loop polls again and returns settled after it flips
(e) timeout path returns a timeout message with a partial report
(f) an unrelated live child key is never queried and does not block the return
(g) a terminal notification wakes the waiter long before the fallback interval
"""

from agent.tools.taskflow.tools._shared import tool_coroutine
import asyncio
import importlib
import time
from pathlib import Path
from typing import Any

import pytest

from agent.tools.taskflow.config import StepStatus
from agent.tools.taskflow.registry import store_sqlite

_SESSION = "session-test"

# The family package re-exports the tool under the same name, which shadows the
# submodule for package-attribute traversal. importlib resolves the real module
# from sys.modules, so monkeypatching the registry seam still works.
wait_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_wait_all")

pytestmark = [pytest.mark.unit]

FLOW = "flow-wait"


class _Run:
    """Minimal stand-in for a SubagentRunRecord (only liveness matters here)."""

    def __init__(self, key: str, live: bool | object = True) -> None:
        self.child_session_key = key
        self.live = live
        self.delivery: Any = None


def _step(
    step_id: str,
    status: StepStatus | str,
    child: str | None = None,
    depends_on: list[str] | None = None,
) -> dict:
    step: dict = {
        "step_id": step_id,
        "task": f"task-{step_id}",
        "depends_on": list(depends_on or []),
        "status": status.value if isinstance(status, StepStatus) else status,
    }
    if child is not None:
        step["child_session_key"] = child
    return step


def _patch_registry(
    monkeypatch: pytest.MonkeyPatch,
    runs: dict[str, _Run],
) -> tuple[list[str], list[str]]:
    """Replace the registry seam; return (queried keys, liveness checks)."""
    queried: list[str] = []
    live_checks: list[str] = []

    def fake_get_run(child_session_key: str) -> _Run | None:
        queried.append(child_session_key)
        return runs.get(child_session_key)

    def fake_is_live(run: _Run) -> bool:
        live_checks.append(run.child_session_key)
        live = run.live
        return bool(live()) if callable(live) else bool(live)

    monkeypatch.setattr(wait_mod, "get_run_by_child_session_key", fake_get_run)
    monkeypatch.setattr(wait_mod, "is_live_unended_run", fake_is_live)
    return queried, live_checks


async def _seed(steps: list[dict]) -> None:
    await store_sqlite.create_flow(
        FLOW,
        {"description": "wait probe", "steps": steps, "results": []},
        session_id=_SESSION,
    )


async def _wait(timeout_seconds: float = 5.0) -> str:
    return await tool_coroutine(wait_mod.taskflow_wait_all)(
        FLOW, timeout_seconds=timeout_seconds, poll_interval_seconds=0.01, session_id=_SESSION
    )


# ---------------------------------------------------------------------------
# (a) no dispatched steps -> immediate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_dispatched_steps_returns_immediately(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    # Given a flow whose steps are done/ready/blocked but none dispatched
    queried, live_checks = _patch_registry(monkeypatch, {})
    await _seed(
        [
            _step("step-1", StepStatus.DONE, child="c-done"),
            _step("step-2", StepStatus.READY),
            _step("step-3", StepStatus.BLOCKED),
        ]
    )

    # When wait_all is called
    out = await _wait()

    # Then it returns immediately without touching the registry
    assert "no dispatched" in out.lower()
    assert "Error" not in out
    assert queried == []
    assert live_checks == []
    # ...and the answer is actionable, not a bare no-op: it reports the status
    # counts and names every dispatchable step (the 2026-12-06 Anon run spun on
    # the old one-liner while a 5-blocked flow had no visible way out).
    assert "step_statuses: blocked=1,ready=1,dispatched=0,done=1" in out
    assert "ready step(s) ['step-2'] remain (auto-dispatch failed/disabled)" in out
    assert "retry blocked step(s) ['step-3']" in out


@pytest.mark.asyncio
async def test_all_blocked_report_names_the_retry_and_the_upstream(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """A decision-blocked root parks the DAG; the report names both halves."""
    queried, live_checks = _patch_registry(monkeypatch, {})
    await _seed(
        [
            _step("phase1", StepStatus.BLOCKED),
            _step("phase2", StepStatus.BLOCKED, depends_on=["phase1"]),
        ]
    )

    out = await _wait()

    assert "no dispatched" in out.lower()
    assert "retry blocked step(s) ['phase1']" in out
    assert "step(s) ['phase2'] wait on non-done upstream work" in out
    assert queried == []
    assert live_checks == []


@pytest.mark.asyncio
async def test_terminal_flow_report_does_not_suggest_finish_again(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """A failed/cancelled flow is already closed; never tell it to finish."""
    queried, live_checks = _patch_registry(monkeypatch, {})
    await _seed(
        [
            _step("step-1", StepStatus.DONE, child="c-done"),
            _step("step-2", StepStatus.CANCELLED),
        ]
    )
    flow = await store_sqlite.get_flow(FLOW, _SESSION)
    assert flow is not None
    await store_sqlite.update_flow(
        FLOW,
        flow["expected_revision"],
        session_id=_SESSION,
        status="cancelled",
    )

    out = await _wait()

    assert "no dispatched" in out.lower()
    assert "taskflow(action='finish')" not in out
    assert queried == []
    assert live_checks == []


# ---------------------------------------------------------------------------
# (b) dispatched run is None -> settled (never dereference None)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatched_step_with_none_run_is_settled(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    # Given a dispatched step whose registry run cannot be found (None)
    queried, live_checks = _patch_registry(monkeypatch, {})
    await _seed([_step("step-1", StepStatus.DISPATCHED, child="c-none")])

    # When wait_all is called
    out = await _wait()

    # Then the unknown run is treated as settled, and is_live is never called
    assert "Error" not in out
    assert "settled=True" in out
    assert queried == ["c-none"]
    assert live_checks == []


# ---------------------------------------------------------------------------
# (c) all runs not-live -> immediate settled report
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_all_runs_not_live_returns_settled_report(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    # Given two dispatched steps whose runs are both ended
    runs = {"c1": _Run("c1", live=False), "c2": _Run("c2", live=False)}
    queried, live_checks = _patch_registry(monkeypatch, runs)
    await _seed(
        [
            _step("step-1", StepStatus.DISPATCHED, child="c1"),
            _step("step-2", StepStatus.DISPATCHED, child="c2"),
        ]
    )

    # When wait_all is called
    out = await _wait()

    # Then both are reported settled with no timeout
    assert "Error" not in out
    assert out.count("settled=True") == 2
    assert "timeout" not in out.lower()
    assert sorted(queried) == ["c1", "c2"]
    assert sorted(live_checks) == ["c1", "c2"]


# ---------------------------------------------------------------------------
# (d) a live run is polled until it settles
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_run_is_polled_until_settled(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    # Given a run that is live on the first check then ends
    state = {"checks": 0}

    def _live_once() -> bool:
        state["checks"] += 1
        return state["checks"] == 1

    runs = {"c1": _Run("c1", live=_live_once)}
    queried, live_checks = _patch_registry(monkeypatch, runs)
    await _seed([_step("step-1", StepStatus.DISPATCHED, child="c1")])

    # When wait_all is called
    out = await _wait()

    # Then it slept once and re-checked, returning settled
    assert "Error" not in out
    assert "settled=True" in out
    assert queried == ["c1", "c1"]
    assert live_checks == ["c1", "c1"]


# ---------------------------------------------------------------------------
# (e) timeout path returns a partial report
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_timeout_returns_partial_report(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    # Given a dispatched run that stays live forever
    runs = {"c1": _Run("c1", live=True)}
    queried, live_checks = _patch_registry(monkeypatch, runs)
    monkeypatch.setattr(
        "agent.tools.taskflow.tools._shared.compute_wait_all_timeout",
        lambda _steps, **_kw: 0.005,
    )
    await _seed([_step("step-1", StepStatus.DISPATCHED, child="c1")])

    # When wait_all is called with a tiny deadline
    out = await _wait(timeout_seconds=0.01)

    # Then it reports the timeout and that the step is still unsettled
    assert "timeout" in out.lower()
    assert "settled=False" in out
    assert "c1" in out
    assert len(queried) >= 1


# ---------------------------------------------------------------------------
# (f) an unrelated live child key never blocks the return
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unrelated_live_child_does_not_block(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    # Given the flow's target has no run, but an unrelated child is live
    runs = {"other-child": _Run("other-child", live=True)}
    queried, _ = _patch_registry(monkeypatch, runs)
    await _seed([_step("step-1", StepStatus.DISPATCHED, child="flow-child")])

    # When wait_all is called
    out = await _wait()

    # Then only the flow's own key was queried and it returned settled
    assert "Error" not in out
    assert "settled=True" in out
    assert queried == ["flow-child"]
    assert "other-child" not in queried


# ---------------------------------------------------------------------------
# unknown flow -> Error, never raise
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unknown_flow_returns_error(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    # Given no flow exists
    _patch_registry(monkeypatch, {})

    # When wait_all is called on a missing id
    out = await tool_coroutine(wait_mod.taskflow_wait_all)(
        "ghost-flow", timeout_seconds=0.01, poll_interval_seconds=0.01, session_id=_SESSION
    )

    # Then it returns an Error string
    assert out.startswith("Error:")
    assert "ghost-flow" in out


# ---------------------------------------------------------------------------
# (g) terminal notification wakes the waiter before the fallback interval
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_terminal_notification_wakes_waiter_before_the_fallback(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """A settled child wakes the wait immediately; the poll interval is only the fallback."""
    from agent.tools.subagent.registry import completion_events

    # Given a dispatched child that is still live, with a 10 s fallback interval
    runs = {"c-event": _Run("c-event", live=True)}
    queried, _ = _patch_registry(monkeypatch, runs)
    await _seed([_step("step-1", StepStatus.DISPATCHED, child="c-event")])
    baseline = completion_events.active_subscription_count()

    async def _wait_long() -> str:
        return await tool_coroutine(wait_mod.taskflow_wait_all)(
            FLOW, timeout_seconds=30.0, poll_interval_seconds=10.0, session_id=_SESSION
        )

    task = asyncio.create_task(_wait_long())
    try:
        # Wait until the tool performed its first (still-live) check.
        for _ in range(200):
            if queried:
                break
            await asyncio.sleep(0.01)
        assert queried, "wait_all never performed its first check"
        assert completion_events.active_subscription_count() == baseline + 1

        # When the child turns terminal and publishes its transition
        runs["c-event"].live = False
        completion_events.notify_run_terminal("c-event", run_id="run-event")

        # Then the waiter returns far below the 10 s fallback.
        out = await asyncio.wait_for(task, timeout=3.0)
        assert "Error" not in out
        assert "settled=True" in out
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    # And the tool released its subscription on the way out.
    assert completion_events.active_subscription_count() == baseline


@pytest.mark.asyncio
async def test_missed_notification_still_returns_on_the_fallback_poll(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """No publication at all: the bounded fallback poll observes settlement (no hang)."""
    # Given a run that is live on the first check and dead afterwards, and NO
    # terminal notification (a missed-event scenario).
    state = {"checks": 0}

    def _live_once() -> bool:
        state["checks"] += 1
        return state["checks"] == 1

    runs = {"c-missed": _Run("c-missed", live=_live_once)}
    _patch_registry(monkeypatch, runs)
    await _seed([_step("step-1", StepStatus.DISPATCHED, child="c-missed")])

    started_at = time.monotonic()
    out = await tool_coroutine(wait_mod.taskflow_wait_all)(
        FLOW, timeout_seconds=5.0, poll_interval_seconds=0.05, session_id=_SESSION
    )

    # Then the fallback interval drove the re-check and the wait returned.
    assert "Error" not in out
    assert "settled=True" in out
    assert time.monotonic() - started_at < 1.0


@pytest.mark.asyncio
async def test_pending_delivery_keeps_run_unsettled(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """Execution terminal + delivery pending means auto-resume has not run yet."""
    from types import SimpleNamespace

    runs = {"c1": _Run("c1", live=False)}
    runs["c1"].delivery = SimpleNamespace(status=SimpleNamespace(value="pending"))
    _patch_registry(monkeypatch, runs)
    monkeypatch.setattr(
        "agent.tools.taskflow.tools._shared.compute_wait_all_timeout",
        lambda _steps, **_kw: 0.02,
    )
    await _seed([_step("step-1", StepStatus.DISPATCHED, child="c1")])

    out = await _wait(timeout_seconds=0.03)

    assert "timeout" in out.lower()
    assert "settled=False" in out


def test_format_report_points_out_auto_resumed_steps() -> None:
    report = [("step-1", "c1", True)]
    steps = [{"step_id": "step-1", "status": "done", "task": "x", "depends_on": []}]
    out = wait_mod._format_report(FLOW, report, timed_out=False, steps=steps)
    assert "step_status=done" in out
    assert "already advanced" in out
    assert "call taskflow(action='resume')" not in out.lower()


def test_format_report_keeps_manual_resume_prompt_for_dispatched_steps() -> None:
    report = [("step-1", "c1", True)]
    steps = [{"step_id": "step-1", "status": "dispatched", "task": "x", "depends_on": []}]
    out = wait_mod._format_report(FLOW, report, timed_out=False, steps=steps)
    assert "step_status=dispatched" in out
    assert "call taskflow(action='resume')" in out.lower()


@pytest.mark.asyncio
async def test_wait_all_reports_manual_dispatch_checkpoint_for_auto_false_ready_step(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    _patch_registry(monkeypatch, {})
    manual = _step("step-2", StepStatus.READY)
    manual["auto"] = False
    await _seed([_step("step-1", StepStatus.DONE, child="c-done"), manual])

    out = await _wait()

    assert "Manual dispatch checkpoint" in out, out
    assert "step(s) ['step-2'] are READY but require manual dispatch" in out, out
    assert "ready step(s) ['step-2'] remain (auto-dispatch failed/disabled)" not in out


def test_complete_report_marks_auto_false_ready_step() -> None:
    manual = _step("step-2", StepStatus.READY)
    manual["auto"] = False
    flow = {
        "status": "running",
        "state": {"steps": [_step("step-1", StepStatus.DONE, child="c-done"), manual]},
    }

    out = wait_mod._format_complete_report(FLOW, flow)

    assert "Manual dispatch checkpoint" in out, out
    assert "step(s) ['step-2'] are READY but require manual dispatch" in out, out


# ---------------------------------------------------------------------------
# (h) whole-flow wait: follow auto-dispatched waves and terminal/stuck stops
# ---------------------------------------------------------------------------


async def _update_steps(steps: list[dict]) -> None:
    flow = await store_sqlite.get_flow(FLOW, _SESSION)
    assert flow is not None
    state = dict(flow["state"])
    state["steps"] = steps
    await store_sqlite.update_flow(
        FLOW, flow["expected_revision"], session_id=_SESSION, state=state
    )


@pytest.mark.asyncio
async def test_wait_all_follows_auto_dispatched_wave_until_flow_stops(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """The first wave settling is not the end: keep waiting for the next wave."""
    from agent.tools.subagent.registry import completion_events

    runs = {"c1": _Run("c1", live=True), "c2": _Run("c2", live=True)}
    queried: list[str] = []

    def fake_get_run(child_session_key: str) -> _Run | None:
        queried.append(child_session_key)
        return runs.get(child_session_key)

    monkeypatch.setattr(wait_mod, "get_run_by_child_session_key", fake_get_run)
    monkeypatch.setattr(wait_mod, "is_live_unended_run", lambda run: bool(run.live))
    await _seed(
        [
            _step("step-1", StepStatus.DISPATCHED, child="c1"),
            _step("step-2", StepStatus.BLOCKED, depends_on=["step-1"]),
        ]
    )

    async def _wait_task() -> str:
        return await tool_coroutine(wait_mod.taskflow_wait_all)(
            FLOW, timeout_seconds=5.0, poll_interval_seconds=0.01, session_id=_SESSION
        )

    task = asyncio.create_task(_wait_task())
    try:
        for _ in range(300):
            if "c1" in queried:
                break
            await asyncio.sleep(0.01)
        assert "c1" in queried

        # Auto-resume settles step-1 and dispatches step-2 while wait_all runs.
        await _update_steps(
            [
                _step("step-1", StepStatus.DONE, child="c1"),
                _step("step-2", StepStatus.DISPATCHED, child="c2", depends_on=["step-1"]),
            ]
        )
        runs["c1"].live = False
        completion_events.notify_run_terminal("c1", run_id="r1")

        for _ in range(300):
            if "c2" in queried:
                break
            await asyncio.sleep(0.01)
        assert "c2" in queried, "wait_all returned after wave 1 instead of following step-2"
        assert not task.done(), "wait_all must keep running while step-2 is live"

        # The second wave completes: now the whole flow has no dispatched steps.
        await _update_steps(
            [
                _step("step-1", StepStatus.DONE, child="c1"),
                _step("step-2", StepStatus.DONE, child="c2", depends_on=["step-1"]),
            ]
        )
        runs["c2"].live = False
        completion_events.notify_run_terminal("c2", run_id="r2")

        out = await asyncio.wait_for(task, timeout=3.0)
        assert "TaskFlow wait_all complete" in out, out
        assert "no dispatched steps left" in out
        assert "done=2" in out
        assert "timeout" not in out.lower()
        assert "step_status=" not in out, "done steps need not be listed in the detail lines"
        assert "taskflow(action='finish')" in out
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_wait_all_reports_blocked_step_after_wave_stops(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """A blocked/judge-stopped step ends the whole-flow wait with a decision."""
    from agent.tools.subagent.registry import completion_events

    runs = {"c1": _Run("c1", live=True)}
    queried: list[str] = []

    def fake_get_run(child_session_key: str) -> _Run | None:
        queried.append(child_session_key)
        return runs.get(child_session_key)

    monkeypatch.setattr(wait_mod, "get_run_by_child_session_key", fake_get_run)
    monkeypatch.setattr(wait_mod, "is_live_unended_run", lambda run: bool(run.live))
    await _seed(
        [
            _step("step-1", StepStatus.DISPATCHED, child="c1"),
            _step("step-2", StepStatus.BLOCKED, depends_on=["step-1"]),
        ]
    )

    async def _wait_task() -> str:
        return await tool_coroutine(wait_mod.taskflow_wait_all)(
            FLOW, timeout_seconds=5.0, poll_interval_seconds=0.01, session_id=_SESSION
        )

    task = asyncio.create_task(_wait_task())
    try:
        for _ in range(300):
            if "c1" in queried:
                break
            await asyncio.sleep(0.01)
        blocked = _step("step-2", StepStatus.BLOCKED, depends_on=["step-1"])
        blocked["block_reason"] = "judge requested a decision"
        await _update_steps([_step("step-1", StepStatus.DONE, child="c1"), blocked])
        runs["c1"].live = False
        completion_events.notify_run_terminal("c1", run_id="r1")

        out = await asyncio.wait_for(task, timeout=3.0)
        assert "TaskFlow wait_all complete" in out, out
        assert "step_status=blocked" in out
        assert "judge requested a decision" in out
        assert "retry blocked step(s) ['step-2']" in out
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def test_wait_all_declares_skip_heartbeat_metadata():
    from agent.tools.taskflow import build_taskflow_tools

    assert wait_mod.taskflow_wait_all.metadata.get("skip_heartbeat") is True
    merged = {tool.name: tool for tool in build_taskflow_tools()}
    metadata = merged["taskflow"].metadata or {}
    assert "wait_all" in metadata.get("skip_heartbeat_actions", ())
