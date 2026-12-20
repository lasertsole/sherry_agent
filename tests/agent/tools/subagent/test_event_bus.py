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
