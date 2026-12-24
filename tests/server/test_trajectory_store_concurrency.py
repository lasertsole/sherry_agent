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

    assert first_read == []
    assert len(events) == 1
    assert events[0]["turn_id"] == "turn-1"
