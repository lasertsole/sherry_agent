"""TDD tests for ``ChannelManager`` bus consumers.

Regression target: the outbound queue must have EXACTLY ONE consumer,
``_dispatch_outbound``. The removed ``_outbound_consume_loop`` raced it on
``bus.consume_outbound()`` and silently dropped every message it won (its
consumer only registered the session, it never called ``channel.send``).

Also pins the routing contract shared by both directions: a message is handled
by the channel named in ``msg.channel`` — never broadcast to every configured
channel.
"""

import asyncio
import contextlib
from typing import Any, cast

import pytest
from pub.types.bus import InboundMessage, OutboundMessage

from bus import MessageBus
from channels.base import BaseChannel
from channels.manager import ChannelManager

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


class _FakeBus:
    def __init__(self, inbound=None, outbound=None):
        self._inbound = list(inbound or [])
        self._outbound = list(outbound or [])

    async def consume_inbound(self):
        if not self._inbound:
            await asyncio.Event().wait()  # suspend until cancelled
        return self._inbound.pop(0)

    async def consume_outbound(self):
        if not self._outbound:
            await asyncio.Event().wait()  # suspend until cancelled
        return self._outbound.pop(0)


class _FakeChannel:
    def __init__(self, name: str):
        self.name = name
        self.sent: list[OutboundMessage] = []

    async def send(self, msg: OutboundMessage) -> None:
        self.sent.append(msg)


def _make_manager(
    bus: _FakeBus,
    *,
    inbound_consumer=None,
    outbound_consumer=None,
    channels=("qq",),
) -> tuple[ChannelManager, dict[str, _FakeChannel]]:
    manager = ChannelManager.__new__(ChannelManager)
    fake_channels: dict[str, _FakeChannel] = {name: _FakeChannel(name) for name in channels}
    # Test-double boundary: the manager's private slots are typed against the
    # production MessageBus/BaseChannel, but these loops only need the fakes'
    # consume/send methods.
    manager._bus = cast("MessageBus", bus)
    manager._channels = cast("dict[str, BaseChannel]", fake_channels)
    manager._config = cast("dict[str, str]", {name: {} for name in channels})
    manager._inbound_consumer = inbound_consumer
    manager._outbound_consumer = outbound_consumer
    return manager, fake_channels


def _inbound_msg(channel: str = "qq") -> InboundMessage:
    return InboundMessage(channel=channel, chat_id="c1", content="hi", sender_id="u1")


def _outbound_msg(channel: str = "qq") -> OutboundMessage:
    return OutboundMessage(channel=channel, chat_id="c1", content="reply")


async def _run_until(task: asyncio.Task[Any], predicate, *, timeout: float = 2.0) -> None:
    try:
        for _ in range(int(timeout / 0.02)):
            await asyncio.sleep(0.02)
            if predicate():
                return
        raise AssertionError("predicate never became true")
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class TestSingleConsumer:
    def test_outbound_has_no_second_consumer(self):
        """The racing second outbound consumer must not exist (regression #1)."""
        assert not hasattr(ChannelManager, "_outbound_consume_loop")
        assert not hasattr(ChannelManager, "_consume_loop")


class TestInboundRouting:
    def test_inbound_routes_to_msg_channel_only(self):
        calls: list[tuple[InboundMessage, BaseChannel]] = []

        async def _consumer(msg: InboundMessage, channel: BaseChannel) -> None:
            calls.append((msg, channel))

        bus = _FakeBus(inbound=[_inbound_msg("qq")])
        manager, _ = _make_manager(bus, inbound_consumer=_consumer, channels=("qq", "other"))

        async def _scenario():
            await _run_until(
                asyncio.create_task(manager._inbound_consume_loop()), lambda: len(calls) >= 1
            )

        asyncio.run(_scenario())

        assert len(calls) == 1
        msg, channel = calls[0]
        assert msg.content == "hi"
        assert channel.name == "qq"  # not broadcast to "other"

    def test_inbound_unknown_channel_is_dropped(self):
        calls: list[tuple[InboundMessage, BaseChannel]] = []

        async def _consumer(msg: InboundMessage, channel: BaseChannel) -> None:
            calls.append((msg, channel))

        bus = _FakeBus(inbound=[_inbound_msg("ghost")])
        manager, _ = _make_manager(bus, inbound_consumer=_consumer, channels=("qq",))

        async def _scenario():
            await _run_until(
                asyncio.create_task(manager._inbound_consume_loop()),
                lambda: False,
                timeout=0.3,
            )

        with pytest.raises(AssertionError):
            asyncio.run(_scenario())
        assert calls == []

    def test_no_registered_inbound_consumer_means_no_calls(self):
        bus = _FakeBus(inbound=[_inbound_msg()])
        manager, _ = _make_manager(bus)  # consumer left None

        async def _scenario():
            task = asyncio.create_task(manager._inbound_consume_loop())
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(_scenario())  # no crash; message consumed and dropped


class TestOutboundDispatch:
    def test_send_called_exactly_once_and_consumer_only_for_target(self):
        consumer_calls: list[tuple[OutboundMessage, BaseChannel]] = []

        async def _consumer(msg: OutboundMessage, channel: BaseChannel) -> None:
            consumer_calls.append((msg, channel))

        bus = _FakeBus(outbound=[_outbound_msg("qq")])
        manager, fakes = _make_manager(bus, outbound_consumer=_consumer, channels=("qq", "other"))
        qq = fakes["qq"]
        other = fakes["other"]

        async def _scenario():
            await _run_until(
                asyncio.create_task(manager._dispatch_outbound()),
                lambda: len(qq.sent) >= 1,
            )

        asyncio.run(_scenario())

        assert len(qq.sent) == 1
        assert qq.sent[0].content == "reply"
        assert other.sent == []
        assert len(consumer_calls) == 1
        assert consumer_calls[0][1].name == "qq"

    def test_consumer_exception_is_fail_open_and_delivery_still_happens(self):
        consumer_calls: list[str] = []

        async def _consumer(msg: OutboundMessage, channel: BaseChannel) -> None:
            consumer_calls.append(channel.name)
            raise RuntimeError("consumer boom")

        bus = _FakeBus(outbound=[_outbound_msg("qq")])
        manager, fakes = _make_manager(bus, outbound_consumer=_consumer)
        qq = fakes["qq"]

        async def _scenario():
            await _run_until(
                asyncio.create_task(manager._dispatch_outbound()),
                lambda: len(qq.sent) >= 1,
            )

        asyncio.run(_scenario())

        assert consumer_calls == ["qq"]
        assert len(qq.sent) == 1  # delivery was not blocked by the failing consumer

    def test_unknown_channel_is_dropped_without_send(self):
        bus = _FakeBus(outbound=[_outbound_msg("ghost")])
        manager, fakes = _make_manager(bus)

        async def _scenario():
            await _run_until(
                asyncio.create_task(manager._dispatch_outbound()),
                lambda: False,
                timeout=0.3,
            )

        with pytest.raises(AssertionError):
            asyncio.run(_scenario())
        assert fakes["qq"].sent == []
