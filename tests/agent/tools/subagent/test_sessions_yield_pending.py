"""sessions_yield must treat PENDING (lane-queued) children as active."""

from typing import cast

import pytest
from langchain_core.tools import StructuredTool

from agent.tools.subagent.registry import (
    clear as clear_registry,
    complete_run,
    register_run,
    register_yield_event,
    remove_yield_event,
    wake_yield_if_all_children_settled,
)
from agent.tools.subagent.tools.sessions_yield import SessionsYieldTool
from agent.tools.subagent.types.registry import RunOutcome, RunOutcomeStatus

pytestmark = [pytest.mark.integration]


SESSION_ID = "pending_yield"
SESSION_KEY = f"agent:main:session:{SESSION_ID}"


@pytest.fixture(autouse=True)
def _clean():
    clear_registry()
    yield
    remove_yield_event(SESSION_KEY)
    clear_registry()


def _register_pending_child() -> str:
    run = register_run(
        child_session_key="agent:main:subagent:pending_yield_child",
        requester_session_key=SESSION_KEY,
        task="queued task",
        depth=1,
    )
    return run.run_id


class TestSessionsYieldPending:
    @pytest.mark.asyncio
    async def test_yield_waits_for_pending_child(self):
        _register_pending_child()
        tool = SessionsYieldTool(session_id=SESSION_ID)

        result = await tool._arun(timeout_seconds=0.15)

        assert "timed out" in result.lower()

    @pytest.mark.asyncio
    async def test_wake_blocks_until_pending_child_settles(self):
        run_id = _register_pending_child()
        event = register_yield_event(SESSION_KEY)

        assert await wake_yield_if_all_children_settled(SESSION_KEY) is False
        assert not event.is_set()

        complete_run(run_id, RunOutcome(status=RunOutcomeStatus.OK))

        assert await wake_yield_if_all_children_settled(SESSION_KEY) is True
        assert event.is_set()


class TestSessionsYieldProgress:
    """A parked turn must not leave the socket silent (measured 323 s wait)."""

    @pytest.mark.asyncio
    async def test_a_progress_frame_is_published_while_waiting(self, monkeypatch):
        import agent.tools.subagent.tools.sessions_yield as yield_module
        import runtime.hooks as hooks

        _register_pending_child()
        frames: list[tuple[str, dict]] = []

        async def _broadcast(session_id: str, payload: dict) -> int:
            frames.append((session_id, payload))
            return 1

        monkeypatch.setattr(
            hooks, "resolve", lambda name: _broadcast if name == hooks.WS_PUSH else None
        )
        monkeypatch.setattr(yield_module, "_YIELD_PROGRESS_INTERVAL_S", 0.01)

        tool = SessionsYieldTool(session_id=SESSION_ID)
        result = await tool._arun(timeout_seconds=0.12)

        assert "timed out" in result.lower()
        assert frames, "no progress frame was published while waiting"
        session_id, payload = frames[0]
        assert session_id == SESSION_ID
        assert payload["event"] == "subagent_wait"
        assert payload["pending"] >= 1
        assert payload["waited_s"] >= 0
        # A bare count told an operator nothing during a 600 s wait; the frame
        # must name the child holding the turn.
        waited = payload["waited_children"]
        assert waited and waited[0]["child"] == "agent:main:subagent:pending_yield_child"
        assert waited[0]["status"] in {"pending", "running", "interrupted"}
        assert waited[0]["task"]
        # A queued child has no started_at yet, so age_s is absent (the unit
        # test covers the started-child age).


class TestRuntimeYieldProgress:
    """The REGISTERED tool (runtime_tools) must publish the same progress frames.

    ``build_subagent_runtime_tools`` is what the main agent registers; the
    build-time ``SessionsYieldTool`` is not. Both now share
    ``yield_progress.publish_yield_progress`` so a builder swap cannot drop the
    frames again.
    """

    @pytest.mark.asyncio
    async def test_runtime_yield_publishes_progress_while_waiting(self, monkeypatch):
        from agent.tools.subagent.tools import runtime_tools

        _register_pending_child()
        frames: list[tuple[str, int, float, list | None]] = []

        async def _publish(session_id: str, pending: int, waited_s: float, children=None) -> None:
            frames.append((session_id, pending, waited_s, children))

        monkeypatch.setattr(runtime_tools, "publish_yield_progress", _publish)
        monkeypatch.setattr(runtime_tools, "YIELD_PROGRESS_INTERVAL_S", 0.01)

        # @tool is typed as BaseTool; at runtime it is a StructuredTool.
        yield_tool = cast(StructuredTool, runtime_tools.sessions_yield_runtime_tool)
        assert yield_tool.coroutine is not None
        result = await yield_tool.coroutine(session_id=SESSION_ID, timeout_seconds=0.12)

        assert "timed out" in result.lower()
        assert frames, "the registered tool published no progress frame"
        session_id, pending, waited_s, children = frames[0]
        assert session_id == SESSION_ID
        assert pending >= 1
        assert waited_s >= 0
        assert children and children[0]["child"] == "agent:main:subagent:pending_yield_child"


class TestDescribePendingChildren:
    """The waited-children snapshot is bounded and reads the record duck-typed."""

    def test_bounds_the_list_and_carries_identity_status_and_age(self):
        from types import SimpleNamespace

        from agent.tools.subagent.tools.yield_progress import describe_pending_children

        def _run(index: int, status: str = "running", started: float | None = 100.0):
            return SimpleNamespace(
                child_session_key=f"agent:main:subagent:child-{index}",
                task=f"  task {index}\n",
                execution=SimpleNamespace(status=status, started_at=started),
            )

        rows = describe_pending_children([_run(i) for i in range(7)], now=160.0)
        assert len(rows) == 5  # bounded regardless of fan-out
        assert rows[0] == {
            "child": "agent:main:subagent:child-0",
            "status": "running",
            "task": "task 0",
            "age_s": 60.0,
        }

    def test_unstarted_child_omits_the_age(self):
        from types import SimpleNamespace

        from agent.tools.subagent.tools.yield_progress import describe_pending_children

        run = SimpleNamespace(
            child_session_key="agent:main:subagent:queued",
            task="queued task",
            execution=SimpleNamespace(status="pending", started_at=None),
        )
        rows = describe_pending_children([run], now=10.0)
        assert rows == [
            {"child": "agent:main:subagent:queued", "status": "pending", "task": "queued task"}
        ]


class TestSessionsYieldLimits:
    """Huge model-provided timeouts are clamped to the depth-ladder child cap."""

    @pytest.mark.asyncio
    async def test_runtime_yield_clamps_timeout(self, monkeypatch):
        from agent.tools.subagent.tools import runtime_tools

        _register_pending_child()
        monkeypatch.setattr(
            "agent.tools.subagent.spawn.plan.resolve_run_timeout_for_requester",
            lambda _key: 0.05,
        )
        yield_tool = cast(StructuredTool, runtime_tools.sessions_yield_runtime_tool)
        assert yield_tool.coroutine is not None

        result = await yield_tool.coroutine(session_id=SESSION_ID, timeout_seconds=99999)

        assert "Yield timed out after 0.05s" in result

    @pytest.mark.asyncio
    async def test_build_time_yield_clamps_timeout(self, monkeypatch):
        _register_pending_child()
        monkeypatch.setattr(
            "agent.tools.subagent.spawn.plan.resolve_run_timeout_for_requester",
            lambda _key: 0.05,
        )

        result = await SessionsYieldTool(session_id=SESSION_ID)._arun(timeout_seconds=99999)

        assert "Yield timed out after 0.05s" in result

    def test_runtime_yield_declares_skip_heartbeat(self):
        from agent.tools.subagent.tools import runtime_tools

        assert runtime_tools.sessions_yield_runtime_tool.metadata.get("skip_heartbeat") is True
