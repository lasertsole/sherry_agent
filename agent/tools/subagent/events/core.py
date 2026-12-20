"""Core event bus for the subagent subsystem internal messaging.

Replaces the project-wide MessageBus dependency with a dedicated async queue
owned entirely by the subagent system. Publishers may run on any thread or
event loop: a wake-up is scheduled on the consumer's own loop instead of
binding the bus itself to one loop.
"""

from __future__ import annotations

import asyncio
import collections
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from loguru import logger


@dataclass
class InboundMessage:
    """Message delivered into a sub-agent session via the event bus.

    Mirrors the shape of ``type.bus.InboundMessage`` so existing consumer
    code (session checkpointer / agent loop) can process it without
    changes.
    """

    channel: str
    sender_id: str
    chat_id: str
    content: str
    timestamp: datetime = field(default_factory=datetime.now)
    media: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None

    @property
    def unique_id(self) -> str:
        return self.session_id or f"{self.channel}:{self.chat_id}"


class EventBus:
    """Thread-safe async event queue for subagent-internal message delivery.

    ``publish_internal`` appends under a mutex and wakes exactly one blocked
    consumer by scheduling ``Future.set_result`` on that consumer's loop with
    ``call_soon_threadsafe``. No loop is bound at construction, so publishing
    from a worker thread or a different loop stays safe and an idle bus costs
    no CPU.
    """

    def __init__(self) -> None:
        self._buffer: collections.deque[InboundMessage] = collections.deque()
        self._mutex = threading.Lock()
        self._waiters: collections.deque[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = (
            collections.deque()
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def publish_internal(self, msg: InboundMessage) -> None:
        """Publish an internal inbound message to the sub-agent event bus."""
        with self._mutex:
            self._buffer.append(msg)
            waiter = self._waiters.popleft() if self._waiters else None
        if waiter is not None:
            self._wake(waiter)
        logger.debug(
            "EventBus.publish_internal: channel={}, session_id={}, content_length={}",
            msg.channel,
            msg.session_id,
            len(msg.content),
        )

    async def consume(self) -> InboundMessage:
        """Consume the next message, blocking without polling until one arrives."""
        while True:
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[None] | None = None
            with self._mutex:
                if self._buffer:
                    msg = self._buffer.popleft()
                else:
                    msg = None
                    waiter = loop.create_future()
                    self._waiters.append((loop, waiter))
            if msg is not None:
                logger.debug(
                    "EventBus.consume: channel={}, session_id={}, remaining={}",
                    msg.channel,
                    msg.session_id,
                    self.size,
                )
                return msg
            try:
                assert waiter is not None
                await waiter
            except asyncio.CancelledError:
                # A published message stays in the buffer for the next consumer;
                # only this consumer's registration is withdrawn.
                with self._mutex:
                    try:
                        if waiter is not None:
                            self._waiters.remove((loop, waiter))
                    except ValueError:
                        pass
                raise

    @property
    def size(self) -> int:
        """Number of pending messages in the buffer."""
        with self._mutex:
            return len(self._buffer)

    @staticmethod
    def _wake(waiter: tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]) -> None:
        """Schedule a wake-up on the waiter's loop, tolerating a closed loop."""
        loop, future = waiter

        def resolve() -> None:
            if not future.done():
                future.set_result(None)

        try:
            loop.call_soon_threadsafe(resolve)
        except RuntimeError:  # pragma: no cover - consumer loop already closed
            logger.debug("EventBus: dropping wake-up for a closed consumer loop")


# ------------------------------------------------------------------
# Module-level singleton (per-runtime)
# ------------------------------------------------------------------
_BUS: EventBus | None = None


def get_event_bus() -> EventBus:
    """Return the process-wide singleton ``EventBus`` instance."""
    global _BUS
    if _BUS is None:
        _BUS = EventBus()
    return _BUS
