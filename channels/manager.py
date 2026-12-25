"""Channel manager for coordinating chat channels."""

import json
import asyncio
from loguru import logger
from bus import MessageBus
from .base import BaseChannel
from config import PLUGINS_PATH
from asyncio import AbstractEventLoop
from typing import Any
from collections.abc import Callable, Awaitable
from pub.types.bus import InboundMessage, OutboundMessage


class ChannelConfigError(ValueError):
    """A channel's configuration is invalid (e.g. an empty ``allowFrom`` list)."""


class _ChannelRegistry:
    """Startup concerns of the channel system: config loading, plugin-channel
    discovery and allow-from validation.

    Instances hold no runtime state — :meth:`discover` returns the enabled
    channel map and :meth:`validate_allow_from` gates it, so the manager keeps
    owning the live ``_channels`` mapping for routing and lifecycle.
    """

    @staticmethod
    def load_config() -> dict[str, str] | None:
        """Load ``plugins/channels/config.json``; ``None`` when it is missing."""
        channels_json = PLUGINS_PATH / "channels/config.json"
        if not channels_json.exists():
            return None
        return json.loads(channels_json.read_text())

    @staticmethod
    def discover(config: dict[str, str], bus: MessageBus) -> dict[str, BaseChannel]:
        """Instantiate every discovered channel whose config section is enabled."""
        from channels.registry import discover_all

        channels: dict[str, BaseChannel] = {}
        for name, cls in discover_all().items():
            section = config.get(name, None)
            if section is None:
                continue
            enabled = (
                section.get("enabled", False)
                if isinstance(section, dict)
                else getattr(section, "enabled", False)
            )
            if not enabled:
                continue
            try:
                channel = cls(section, bus)
                channels[name] = channel
                logger.info(f"{cls.display_name} channel enabled")
            except Exception as e:
                logger.warning(f"{name} channel not available: {e}")
        return channels

    @staticmethod
    def validate_allow_from(channels: dict[str, BaseChannel]) -> None:
        for name, ch in channels.items():
            if getattr(ch.config, "allow_from", None) == []:
                raise ChannelConfigError(
                    f'Error: "{name}" has empty allowFrom (denies all). '
                    f'Set ["*"] to allow everyone, or add specific user IDs.'
                )


class ChannelManager:
    """
    Manages chat channels and coordinates message routing.

    Responsibilities:
    - Initialize enabled channels (config + discovery delegated to
      ``_ChannelRegistry``)
    - Start/stop channels
    - Route outbound messages
    """

    _bus: MessageBus | None
    _channels: dict[str, BaseChannel]
    _dispatch_task: asyncio.Task | None
    _config: dict[str, str] | None
    _event_loop: AbstractEventLoop | None
    _inbound_consumer: Callable[[InboundMessage, BaseChannel], Awaitable[None]] | None
    _outbound_consumer: Callable[[OutboundMessage, BaseChannel], Awaitable[None]] | None
    _consumer_tasks: list[asyncio.Task]
    _started: bool

    async def _inbound_consume_loop(self) -> None:
        """Drain the inbound bus queue forever, routing each message to the
        channel that produced it (``msg.channel``).

        Outbound is NOT drained here — it has its own dedicated consumer,
        :meth:`_dispatch_outbound`. There is exactly ONE consumer per bus
        direction, each routing by ``msg.channel``. Do NOT add a second
        ``bus.consume_outbound()`` consumer: two consumers race for the same
        queue and the loser's message is silently dropped.
        """
        logger.info("Inbound message consumer loop started")
        bus = self._bus
        if bus is None:
            return
        while True:
            msg = await bus.consume_inbound()
            logger.debug(
                f"Processing inbound message: channel={msg.channel}, chat_id={msg.chat_id}"
            )

            if self._inbound_consumer is None:
                continue
            channel = self._channels.get(msg.channel)
            if channel is None:
                logger.warning(f"Unknown channel: {msg.channel}")
                continue
            await self._inbound_consumer(msg, channel)

    def set_inbound_consumer(
        self, inbound_consumer: Callable[[InboundMessage, BaseChannel], Awaitable[None]]
    ) -> None:
        """Bind the callback invoked for every inbound message."""
        self._inbound_consumer = inbound_consumer

    def set_outbound_consumer(
        self, outbound_consumer: Callable[[OutboundMessage, BaseChannel], Awaitable[None]]
    ) -> None:
        """Bind the callback invoked for every outbound message."""
        self._outbound_consumer = outbound_consumer

    def __init__(self, config: dict[str, str] | None = None, bus: MessageBus | None = None):
        # Set BEFORE the early return below: config-less managers stay usable.
        self._bus = None
        self._channels = {}
        self._dispatch_task = None
        self._config = None
        self._event_loop = None
        self._inbound_consumer = None
        self._outbound_consumer = None
        self._consumer_tasks = []
        self._started = False

        if config is None:
            config = _ChannelRegistry.load_config()
            if config is None:
                return

        if bus is None:
            bus = MessageBus()
        self._bus = bus
        self._config = config
        self._channels = _ChannelRegistry.discover(config, bus)
        _ChannelRegistry.validate_allow_from(self._channels)

        # If an event loop is already running, use it; otherwise create a new one.
        try:
            self._event_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._event_loop = asyncio.new_event_loop()

    @staticmethod
    async def _start_channel(name: str, channel: BaseChannel) -> None:
        """Start a channel and log any exceptions."""
        try:
            await channel.start()
        except Exception as e:
            logger.exception(f"Failed to start channel {name}: {e}")

    def start_service(self) -> None:
        """Schedule all channels and the dispatcher on the event loop, then return.

        Non-blocking: the calling thread is never parked here —
        the caller owns running ``self._event_loop`` (``run_forever()``).
        """
        if self._started:
            return

        if not self._channels:
            logger.warning("No channels enabled")
            return

        if self._event_loop is None:
            logger.warning("Channel manager has no event loop; cannot start service")
            return

        self._started = True
        logger.info(f"Starting channel manager service: channel_count={len(self._channels)}")

        # Start outbound dispatcher — the ONLY consumer of the outbound queue.
        # Do not schedule a second outbound consumer here: two consumers on
        # ``bus.consume_outbound()`` race and silently drop messages.
        self._dispatch_task = self._event_loop.create_task(self._dispatch_outbound())

        self._consumer_tasks = [
            self._event_loop.create_task(self._inbound_consume_loop()),
        ]

        for name, channel in self._channels.items():
            logger.info(f"Starting {name} channel...")
            self._consumer_tasks.append(
                self._event_loop.create_task(self._start_channel(name, channel))
            )

    async def stop_service(self) -> None:
        """Stop all channels and the dispatcher."""
        logger.info("Stopping all channels...")

        if self._dispatch_task:
            self._dispatch_task.cancel()
            logger.debug("Dispatcher task cancelled")

        for task in self._consumer_tasks:
            task.cancel()
        if self._consumer_tasks:
            await asyncio.gather(*self._consumer_tasks, return_exceptions=True)
            logger.debug("Consumer tasks cancelled: count={}", len(self._consumer_tasks))
        self._consumer_tasks = []

        tasks = []
        for name, channel in self._channels.items():
            try:
                tasks.append(asyncio.create_task(channel.stop()))
            except Exception as e:
                logger.error(f"Error stopping {name}: {e}")

        await asyncio.gather(*tasks, return_exceptions=True)
        logger.info(f"All channels stopped: channel_count={len(self._channels)}")

        if self._event_loop is not None:
            self._event_loop.stop()
            self._event_loop = None
        self._started = False
        logger.info("Channel manager service stopped")

    async def _dispatch_outbound(self) -> None:
        """Sole consumer of the outbound bus queue: route each message to the
        channel named in ``msg.channel`` and deliver it.

        The optional ``_outbound_consumer`` side effect runs first for the
        TARGET channel only and is fail-open — an exception is logged and never
        blocks delivery. Do NOT add a second consumer of
        ``bus.consume_outbound()``: it would race this dispatcher and silently
        drop messages it wins.
        """
        logger.info("Outbound dispatcher started")
        bus = self._bus
        if bus is None:
            return

        while True:
            try:
                msg = await asyncio.wait_for(bus.consume_outbound(), timeout=1.0)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            channel = self._channels.get(msg.channel)
            if channel is None:
                logger.warning(f"Unknown channel: {msg.channel}")
                continue

            if self._outbound_consumer is not None:
                try:
                    await self._outbound_consumer(msg, channel)
                except Exception as e:
                    logger.error(f"Outbound consumer failed for {msg.channel}: {e}")

            try:
                await channel.send(msg)
            except Exception as e:
                logger.error(f"Error sending to {msg.channel}: {e}")

    def get_channel(self, name: str) -> BaseChannel | None:
        """Get a channel by name."""
        return self._channels.get(name)

    def get_status(self) -> dict[str, Any]:
        """Get status of all channels."""
        return {
            name: {"enabled": True, "running": channel.is_running}
            for name, channel in self._channels.items()
        }

    def get_bus(self) -> MessageBus:
        """Get the message bus."""
        if self._bus is None:
            raise RuntimeError("channel manager is not started")
        return self._bus

    def get_event_loop(self) -> asyncio.AbstractEventLoop:
        """Get the event loop."""
        if self._event_loop is None:
            raise RuntimeError("channel manager is not started")
        return self._event_loop

    @property
    def enabled_channels(self) -> list[str]:
        """Get list of enabled channel names."""
        return list(self._channels.keys())


_channel_manager: ChannelManager | None = None


def get_channel_manager() -> ChannelManager:
    """Lazy singleton accessor (no instantiation at import time)."""
    global _channel_manager
    if _channel_manager is None:
        _channel_manager = ChannelManager()
    return _channel_manager


def __getattr__(name: str) -> Any:
    if name == "channel_manager":
        return get_channel_manager()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
