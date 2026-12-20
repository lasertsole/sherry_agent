import pytest
from agent.tools.subagent.hooks.base import (
    SubagentStartEvent,
    SubagentStopEvent,
    register_start_hook,
    register_stop_hook,
    fire_start_hooks,
    fire_stop_hooks,
    clear_hooks,
)
from agent.tools.subagent.hooks.progress import (
    clear_all_hooks,
    fire_progress_hook,
    fire_spawned_hook,
    register_progress_hook,
    register_spawned_hook,
)
from agent.tools.subagent.types.registry import SubagentRunRecord


pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean_hooks():
    clear_hooks()
    clear_all_hooks()
    yield
    clear_hooks()
    clear_all_hooks()


def _make_run() -> SubagentRunRecord:
    return SubagentRunRecord(
        run_id="r1",
        child_session_key="agent:main:subagent:abc",
        requester_session_key="agent:main:session:p1",
        task="test",
    )


class TestHooks:
    @pytest.mark.asyncio
    async def test_start_hook(self):
        received = []

        async def on_start(event):
            received.append(event)

        register_start_hook(on_start)
        event = SubagentStartEvent(
            parent_session_key="parent",
            child_session_key="child",
            child_role="leaf",
            child_goal="do something",
        )
        await fire_start_hooks(event)
        assert len(received) == 1
        assert received[0].child_goal == "do something"

    @pytest.mark.asyncio
    async def test_stop_hook(self):
        received = []

        async def on_stop(event):
            received.append(event)

        register_stop_hook(on_stop)
        event = SubagentStopEvent(
            parent_session_key="parent",
            child_session_key="child",
            child_role="leaf",
            child_status="ok",
            child_summary="done",
        )
        await fire_stop_hooks(event)
        assert len(received) == 1
        assert received[0].child_summary == "done"

    @pytest.mark.asyncio
    async def test_multiple_hooks(self):
        count = [0]

        async def hook1(event):
            count[0] += 1

        async def hook2(event):
            count[0] += 10

        register_start_hook(hook1)
        register_start_hook(hook2)
        await fire_start_hooks(
            SubagentStartEvent(
                parent_session_key="p", child_session_key="c", child_role="leaf", child_goal="t"
            )
        )
        assert count[0] == 11

    @pytest.mark.asyncio
    async def test_hook_exception_does_not_stop_others(self):
        count = [0]

        async def bad_hook(event):
            raise RuntimeError("fail")

        async def good_hook(event):
            count[0] += 1

        register_start_hook(bad_hook)
        register_start_hook(good_hook)
        await fire_start_hooks(
            SubagentStartEvent(
                parent_session_key="p", child_session_key="c", child_role="leaf", child_goal="t"
            )
        )
        assert count[0] == 1

    @pytest.mark.asyncio
    async def test_clear_hooks(self):
        async def _noop(e) -> None:
            return None

        register_start_hook(_noop)
        register_stop_hook(_noop)
        clear_hooks()
        await fire_start_hooks(
            SubagentStartEvent(
                parent_session_key="p", child_session_key="c", child_role="leaf", child_goal="t"
            )
        )


class TestProgressHooks:
    @pytest.mark.asyncio
    async def test_spawned_and_progress_hooks_receive_the_run_and_message(self):
        run = _make_run()
        seen: list[tuple[str, str]] = []

        async def on_spawn(record: SubagentRunRecord) -> None:
            seen.append(("spawned", record.run_id))

        async def on_progress(record: SubagentRunRecord, message: str) -> None:
            seen.append(("progress", message))

        register_spawned_hook(on_spawn)
        register_progress_hook(on_progress)

        await fire_spawned_hook(run)
        await fire_progress_hook(run, "50% done")

        assert seen == [("spawned", "r1"), ("progress", "50% done")]

    @pytest.mark.asyncio
    async def test_progress_hook_error_does_not_stop_others(self):
        run = _make_run()
        seen: list[str] = []

        async def bad_hook(record: SubagentRunRecord, message: str) -> None:
            raise RuntimeError("fail")

        async def good_hook(record: SubagentRunRecord, message: str) -> None:
            seen.append(message)

        register_progress_hook(bad_hook)
        register_progress_hook(good_hook)

        await fire_progress_hook(run, "still delivered")

        assert seen == ["still delivered"]
