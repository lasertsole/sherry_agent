"""Business invariants of the bounded message-bus queue size."""

import pytest

from bus.core import MessageBus
from config.features.infra_side.bus import BUS

pytestmark = [pytest.mark.unit]


def test_queue_is_bounded_and_positive() -> None:
    # bus/core.py rejects maxsize <= 0: zero would silently recreate the
    # unbounded, memory-growing queue that backpressure is meant to prevent.
    maxsize = BUS["queue_maxsize"]
    assert maxsize > 0
    assert maxsize < float("inf")


def test_queue_capacity_survives_a_typical_burst() -> None:
    # Too small a buffer backpressures every channel publish; too large one
    # hides stalls behind an effectively unlimited in-memory backlog.
    assert 100 <= BUS["queue_maxsize"] <= 100_000


def test_default_capacity_bounds_both_bus_queues() -> None:
    bus = MessageBus()
    assert bus.inbound.maxsize == BUS["queue_maxsize"]
    assert bus.outbound.maxsize == BUS["queue_maxsize"]
