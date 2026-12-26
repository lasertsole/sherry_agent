"""TrajectoryStore first-use schema creation is safe under concurrent read/write."""

from __future__ import annotations

import asyncio

import pytest

from server.service.stream.trajectory import TrajectoryStore

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_concurrent_append_and_read_on_fresh_store(tmp_path):
    store = TrajectoryStore(tmp_path / "traj.db")

    append_task = asyncio.create_task(
        store.append(
            "child-session",
            "turn-1",
            "experience",
            {"type": "experience", "system": "ptc", "action": "prefill"},
            seq=0,
        )
    )
    first_read = await store.read("child-session")
    await append_task
    events = await store.read("child-session")

    # Both orders are legal: the concurrent append may commit before or after
    # the first read. What matters is that first-use schema creation never
    # errors and that the single appended event is visible exactly once.
    assert isinstance(first_read, list)
    assert all(event["turn_id"] == "turn-1" for event in first_read)
    assert len(events) == 1
    assert events[0]["turn_id"] == "turn-1"
