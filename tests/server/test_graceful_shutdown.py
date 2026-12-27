"""The hard-exit path settles terminal background children, and nothing else.

``server.__main__`` hard-exits after the signal grace window. In-process tasks
(turns, subagents) die with the process and model daemons are detached children
with their own watchdog; the one orphan source is a
``terminal(run_in_background=True)`` child, which must be tree-killed
synchronously and within a bounded budget.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from agent.tools.terminal.bg_registry import BackgroundTask, BackgroundTaskRegistry
from server import __main__ as server_main

pytestmark = [pytest.mark.unit, pytest.mark.timeout(30)]


def _task(
    task_id: str,
    *,
    session: str = "s1",
    status: str = "running",
    pid: int | None = 4242,
    pgid: int | None = None,
) -> BackgroundTask:
    return BackgroundTask(
        task_id=task_id,
        session_id=session,
        pid=pid,
        command="sleep 300",
        output_path=None,
        started_at=time.monotonic(),
        pgid=pgid,
        status=status,
    )


@pytest.fixture(autouse=True)
def _isolate_background_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a cleanup test tree-kill tasks leaked by earlier test modules."""
    import agent.tools.terminal.bg_registry as bg_registry

    monkeypatch.setattr(bg_registry.background_registry, "kill_all", lambda *, budget=0.5: 0)


@pytest.fixture
def kill_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[int | None, int | None, float, float]]:
    """Record tree kills instead of signalling real processes."""
    import agent.tools.pub_base.process_reap as reap

    calls: list[tuple[int | None, int | None, float, float]] = []

    def _kill(proc, *, pgid=None, grace=1.0, kill_grace=1.0):
        calls.append((getattr(proc, "pid", None), pgid, grace, kill_grace))

    monkeypatch.setattr(reap, "kill_process_tree", _kill)
    return calls


class TestKillAll:
    def test_every_session_is_swept_and_finished_tasks_are_left_alone(self, kill_calls):
        registry = BackgroundTaskRegistry()
        registry.register(_task("a", session="s1", pid=100, pgid=7001))
        registry.register(_task("b", session="s2", pid=200, pgid=7002))
        registry.register(_task("done", session="s1", pid=300, status="completed"))
        registry.register(_task("noid", session="s1", pid=None))

        assert registry.kill_all(budget=0.4) == 2
        assert [(call[0], call[1]) for call in kill_calls] == [(100, 7001), (200, 7002)]

        for task_id in ("a", "b"):
            task = registry.get(task_id)
            assert task is not None and task.status == "killed"
        done = registry.get("done")
        assert done is not None and done.status == "completed"
        noid = registry.get("noid")
        assert noid is not None and noid.status == "running"

    def test_the_total_budget_is_split_across_targets(self, kill_calls):
        registry = BackgroundTaskRegistry()
        registry.register(_task("a", pid=100))
        registry.register(_task("b", pid=200))

        registry.kill_all(budget=0.4)

        assert len(kill_calls) == 2
        assert all(call[2] == pytest.approx(0.2) for call in kill_calls)
        assert all(call[3] == pytest.approx(0.2) for call in kill_calls)

    def test_a_bad_handle_does_not_stop_the_sweep(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.pub_base.process_reap as reap

        seen: list[int] = []

        def _kill(proc, *, pgid=None, grace=1.0, kill_grace=1.0):
            seen.append(proc.pid)
            if proc.pid == 100:
                raise RuntimeError("broken handle")

        monkeypatch.setattr(reap, "kill_process_tree", _kill)
        registry = BackgroundTaskRegistry()
        registry.register(_task("a", pid=100))
        registry.register(_task("b", pid=200))

        assert registry.kill_all(budget=0.4) == 2
        assert seen == [100, 200]
        for task_id in ("a", "b"):
            task = registry.get(task_id)
            assert task is not None and task.status == "killed"

    def test_no_running_target_is_a_quiet_noop(self, kill_calls):
        registry = BackgroundTaskRegistry()
        registry.register(_task("done", status="completed"))

        assert registry.kill_all() == 0
        assert kill_calls == []


class TestDoGracefulCleanup:
    def test_the_config_switch_skips_the_sweep(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.terminal.bg_registry as bg_registry
        import config.features as features

        called: list[float] = []

        def _kill_all(*, budget: float = 0.5) -> int:
            called.append(budget)
            return 0

        monkeypatch.setitem(features.TERMINAL_BG, "kill_on_shutdown", False)
        monkeypatch.setattr(bg_registry.background_registry, "kill_all", _kill_all)

        server_main._do_graceful_cleanup()

        assert called == []

    def test_the_default_path_calls_the_bounded_sweep(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.terminal.bg_registry as bg_registry

        called: list[float] = []

        def _kill_all(*, budget: float = 0.5) -> int:
            called.append(budget)
            return 1

        monkeypatch.setattr(bg_registry.background_registry, "kill_all", _kill_all)

        server_main._do_graceful_cleanup()

        assert called == [server_main._SHUTDOWN_CLEANUP_BUDGET_SECONDS]

    def test_a_cleanup_failure_still_returns(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.terminal.bg_registry as bg_registry

        def _boom(*, budget: float = 0.5) -> int:
            raise RuntimeError("cleanup failed")

        monkeypatch.setattr(bg_registry.background_registry, "kill_all", _boom)

        # Fail-open: a teardown error must neither raise nor delay the exit.
        assert server_main._do_graceful_cleanup() is None

    def test_the_default_path_stops_bridge_and_sweeper(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.subagent.events as events
        import agent.tools.subagent.registry as registry

        calls: list[float] = []
        monkeypatch.setattr(events, "stop_bridge", lambda: calls.append(-1.0))
        monkeypatch.setattr(
            registry, "shutdown_sweeper_blocking", lambda *, timeout: calls.append(timeout) or True
        )

        server_main._do_graceful_cleanup()

        assert calls[0] == -1.0
        assert calls[1] == pytest.approx(server_main._SHUTDOWN_CLEANUP_BUDGET_SECONDS / 2)

    def test_subsystem_stops_run_even_when_background_kill_is_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        import agent.tools.subagent.events as events
        import agent.tools.subagent.registry as registry
        import config.features as features

        called: list[str] = []
        monkeypatch.setitem(features.TERMINAL_BG, "kill_on_shutdown", False)
        monkeypatch.setattr(events, "stop_bridge", lambda: called.append("bridge"))
        monkeypatch.setattr(
            registry,
            "shutdown_sweeper_blocking",
            lambda *, timeout: called.append("sweeper") or True,
        )

        server_main._do_graceful_cleanup()

        assert called == ["bridge", "sweeper"]

    def test_a_subsystem_stop_failure_still_returns(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.subagent.events as events
        import agent.tools.subagent.registry as registry

        def _boom(**_kwargs):
            raise RuntimeError("teardown failed")

        monkeypatch.setattr(events, "stop_bridge", _boom)
        monkeypatch.setattr(registry, "shutdown_sweeper_blocking", _boom)

        assert server_main._do_graceful_cleanup() is None


class _FakeLoop:
    def __init__(self, *, broken: bool = False) -> None:
        self.callbacks: list[Callable[[], None]] = []
        self.broken = broken

    def call_soon_threadsafe(self, cb: Callable[[], None], *args: object) -> None:
        if self.broken:
            raise RuntimeError("Event loop is closed")
        self.callbacks.append(cb)


class _FakeTask:
    def __init__(self, loop: _FakeLoop, *, done: bool = False) -> None:
        self._loop = loop
        self._done = done
        self.cancelled = 0

    def get_loop(self) -> _FakeLoop:
        return self._loop

    def done(self) -> bool:
        return self._done

    def cancel(self) -> None:
        self.cancelled += 1


class TestCancelInflightTurns:
    def test_cleanup_requests_cancellation_first(self, monkeypatch: pytest.MonkeyPatch):
        calls: list[str] = []
        monkeypatch.setattr(
            server_main, "_cancel_inflight_turns", lambda: calls.append("cancel") or 0
        )
        monkeypatch.setattr(
            "agent.tools.subagent.events.stop_bridge", lambda: calls.append("bridge")
        )

        server_main._do_graceful_cleanup()

        assert calls[0] == "cancel"
        assert "bridge" in calls

    def test_cancel_is_scheduled_on_each_owning_loop_once(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.subagent.registry.task_refs as task_refs
        import server.trigger.ws.messages as ws_messages

        loop = _FakeLoop()
        turn = _FakeTask(loop)
        subagent = _FakeTask(loop)
        finished = _FakeTask(loop, done=True)
        monkeypatch.setattr(ws_messages, "_active_tasks", {"s1": turn, "s2": finished})
        monkeypatch.setattr(task_refs, "_task_refs", {"run1": subagent, "run2": turn})
        sleeps: list[float] = []
        monkeypatch.setattr(server_main.time, "sleep", lambda s: sleeps.append(s))

        assert server_main._cancel_inflight_turns() == 2
        # The owning loop runs the scheduled cancellations during the settle window.
        assert len(loop.callbacks) == 2
        for callback in loop.callbacks:
            callback()

        assert turn.cancelled == 1
        assert subagent.cancelled == 1
        assert finished.cancelled == 0
        assert len(sleeps) == 1
        assert 0 < sleeps[0] <= server_main._SHUTDOWN_CLEANUP_BUDGET_SECONDS

    def test_no_live_tasks_is_a_quiet_noop(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.subagent.registry.task_refs as task_refs
        import server.trigger.ws.messages as ws_messages

        monkeypatch.setattr(ws_messages, "_active_tasks", {})
        monkeypatch.setattr(task_refs, "_task_refs", {})
        sleeps: list[float] = []
        monkeypatch.setattr(server_main.time, "sleep", lambda s: sleeps.append(s))

        assert server_main._cancel_inflight_turns() == 0
        assert sleeps == []

    def test_a_closed_loop_does_not_block_exit(self, monkeypatch: pytest.MonkeyPatch):
        import agent.tools.subagent.registry.task_refs as task_refs
        import server.trigger.ws.messages as ws_messages

        broken = _FakeTask(_FakeLoop(broken=True))
        monkeypatch.setattr(ws_messages, "_active_tasks", {"s1": broken})
        monkeypatch.setattr(task_refs, "_task_refs", {})
        monkeypatch.setattr(server_main.time, "sleep", lambda s: None)

        assert server_main._cancel_inflight_turns() == 0
        assert broken.cancelled == 0
