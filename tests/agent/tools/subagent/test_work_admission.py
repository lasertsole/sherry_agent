import pytest
import asyncio
from agent.tools.subagent.registry import work_admission
from agent.tools.subagent.registry.work_admission import (
    is_gateway_draining,
    set_draining,
    run_with_work_admission,
    pending_root_work_count,
    _root_work_tasks,
)


pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean():
    set_draining(False)
    _root_work_tasks.clear()
    yield
    set_draining(False)
    for task in list(_root_work_tasks):
        if not task.done():
            task.cancel()
    _root_work_tasks.clear()


class TestIsGatewayDraining:
    def test_default_not_draining(self):
        assert is_gateway_draining() is False

    def test_set_draining(self):
        set_draining(True)
        assert is_gateway_draining() is True

    def test_unset_draining(self):
        set_draining(True)
        set_draining(False)
        assert is_gateway_draining() is False


class TestRunWithWorkAdmission:
    @pytest.mark.asyncio
    async def test_runs_cooroutine(self):
        done = asyncio.Event()

        async def work():
            done.set()

        await run_with_work_admission(work(), label="test")
        await asyncio.wait_for(done.wait(), timeout=2.0)
        assert done.is_set()

    @pytest.mark.asyncio
    async def test_tracks_task(self):
        event = asyncio.Event()
        task_seen: list[int] = []

        async def work():
            await event.wait()
            task_seen.append(len(_root_work_tasks))

        await run_with_work_admission(work(), label="test")
        assert len(_root_work_tasks) == 1
        event.set()
        for _ in range(20):
            if task_seen:
                break
            await asyncio.sleep(0.001)
        assert task_seen == [1]

    @pytest.mark.asyncio
    async def test_draining_defers(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(work_admission, "_DRAIN_RETRY_DELAY", 0.01)
        set_draining(True)
        done = asyncio.Event()

        async def work():
            done.set()

        await run_with_work_admission(work(), label="test")
        assert done.is_set() is False
        set_draining(False)
        await asyncio.wait_for(done.wait(), timeout=2.0)
        assert done.is_set()

    @pytest.mark.asyncio
    async def test_exception_does_not_crash(self):
        finished = asyncio.Event()

        async def bad_work():
            try:
                raise RuntimeError("test error")
            finally:
                finished.set()

        await run_with_work_admission(bad_work(), label="bad")
        await asyncio.wait_for(finished.wait(), timeout=2.0)
        assert finished.is_set()


class TestPendingRootWorkCount:
    @pytest.mark.asyncio
    async def test_task_removed_after_completion(self):
        done = asyncio.Event()

        async def quick_work():
            done.set()

        await run_with_work_admission(quick_work(), label="quick")
        await asyncio.wait_for(done.wait(), timeout=2.0)
        # The done callback runs on the next loop tick after the task finishes.
        for _ in range(20):
            if not _root_work_tasks:
                break
            await asyncio.sleep(0.001)
        assert pending_root_work_count() == 0
