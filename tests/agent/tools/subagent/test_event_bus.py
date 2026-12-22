"""EventBus wake-up contract: no polling, cross-thread publish, safe cancel."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from agent.tools.subagent.events.core import EventBus, InboundMessage

pytestmark = [pytest.mark.unit]


def _message(content: str = "payload") -> InboundMessage:
    return InboundMessage(channel="system", sender_id="sub", chat_id="chat", content=content)


@pytest.mark.asyncio
async def test_publish_wakes_a_blocked_consumer_without_polling() -> None:
    bus = EventBus()
    consume = asyncio.create_task(bus.consume())
    await asyncio.sleep(0.02)
    assert not consume.done()

    started = time.perf_counter()
    await bus.publish_internal(_message("hello"))
    received = await asyncio.wait_for(consume, timeout=1)

    assert received.content == "hello"
    assert time.perf_counter() - started < 0.05


@pytest.mark.asyncio
async def test_publish_from_a_worker_thread_wakes_the_consumer() -> None:
    bus = EventBus()
    consume = asyncio.create_task(bus.consume())
    await asyncio.sleep(0.02)

    thread = threading.Thread(target=lambda: asyncio.run(bus.publish_internal(_message("thread"))))
    thread.start()
    received = await asyncio.wait_for(consume, timeout=1)
    thread.join(timeout=1)

    assert received.content == "thread"


@pytest.mark.asyncio
async def test_buffered_messages_are_delivered_fifo() -> None:
    bus = EventBus()
    await bus.publish_internal(_message("first"))
    await bus.publish_internal(_message("second"))

    assert (await bus.consume()).content == "first"
    assert (await bus.consume()).content == "second"
    assert bus.size == 0


@pytest.mark.asyncio
async def test_cancelled_consumer_does_not_steal_a_published_message() -> None:
    bus = EventBus()
    consume = asyncio.create_task(bus.consume())
    await asyncio.sleep(0.02)
    consume.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consume

    await bus.publish_internal(_message("kept"))
    assert (await asyncio.wait_for(bus.consume(), timeout=1)).content == "kept"


def test_stop_bridge_cancels_a_foreign_loop_task_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.tools.subagent.events import bridge

    async def _idle_consume_loop() -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(bridge, "_consume_loop", _idle_consume_loop)
    saved = (bridge._bridge_task, bridge._bridge_loop, bridge._running)
    bridge._bridge_task = None
    bridge._bridge_loop = None
    bridge._running = False

    loop = asyncio.new_event_loop()
    ready = threading.Event()
    task_holder: list[asyncio.Task[None]] = []

    def _start() -> None:
        bridge.start_bridge()
        if bridge._bridge_task is not None:
            task_holder.append(bridge._bridge_task)
        ready.set()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        loop.call_soon(_start)
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        assert ready.wait(timeout=5)
        assert len(task_holder) == 1

        bridge.stop_bridge()
        assert bridge._bridge_task is None
        assert bridge._bridge_loop is None
        assert bridge._running is False

        async def _wait_cancel() -> bool:
            try:
                await task_holder[0]
            except asyncio.CancelledError:
                return True
            return False

        assert asyncio.run_coroutine_threadsafe(_wait_cancel(), loop).result(timeout=5) is True
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()
        bridge._bridge_task, bridge._bridge_loop, bridge._running = saved
