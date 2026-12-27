"""P0-2: a subagent run binds its OWN turn scope, not the parent's.

Regression for the child/parent identity split: a subagent task inherits the
parent's ``contextualize`` scope (asyncio task context), so a bare
``logger.contextualize`` would leave the ledger contextvar pointing at the
parent turn. ``_execute_subagent`` now opens a real ``turn_scope`` (contextvar
+ loguru scope in lockstep) and adds ``parent_session_id`` as the join key.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from loguru import logger

from agent.tools.subagent.spawn import lifecycle as lc
from agent.tools.subagent.types.registry import SubagentRunRecord
from agent.trajectory_events import record_experience_event
from runtime import hooks
from runtime.session.turn_scope import current_turn_id
from server.service.stream import trajectory as ts

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _run() -> SubagentRunRecord:
    return SubagentRunRecord(
        run_id="run-1",
        child_session_key="agent:main:subagent:child-1",
        requester_session_key="agent:main:parent-session",
        task="do work",
    )


@pytest.fixture()
def captured_records():
    """A loguru in-memory sink collecting raw record dicts (with ``extra``)."""
    records: list[dict[str, Any]] = []

    def _sink(message):
        records.append(message.record)

    sink_id = logger.add(_sink, level="DEBUG", format="{message}")
    yield records
    logger.remove(sink_id)


async def test_child_logs_carry_child_session_parent_id_and_fresh_turn(
    monkeypatch, captured_records
):
    """a. Child logs get child session + parent_session_id + a non-parent turn."""
    run = _run()
    seen: dict[str, str] = {}

    async def fake_scoped(run_arg, **kwargs):
        seen["turn_id"] = current_turn_id.get()
        logger.info("child inside scope")
        await asyncio.sleep(0)

    monkeypatch.setattr(lc, "_execute_subagent_scoped", fake_scoped)

    # Parent turn is active; the child must NOT inherit it.
    from runtime.session.turn_scope import turn_scope

    with turn_scope("PARENT-TURN", run.requester_session_key):
        await lc._execute_subagent(run, "sys", "user", None, 1.0)

    assert seen["turn_id"] not in ("", "PARENT-TURN")
    child_lines = [r for r in captured_records if r["message"] == "child inside scope"]
    assert child_lines, "child log line not captured"
    extra = child_lines[-1]["extra"]
    assert extra["session_id"] == run.child_session_key
    assert extra["parent_session_id"] == run.requester_session_key
    assert extra["turn_id"] == seen["turn_id"]
    assert extra["agent"] == "subagent"


async def test_child_trajectory_event_lands_on_child_turn_even_without_parent_scope(
    monkeypatch, tmp_path
):
    """b+c. A child event is ledgered (child, child_turn) with no parent scope."""
    run = _run()

    # Wire the agent-side producer to a tmp trajectory store.
    store = ts.TrajectoryStore(tmp_path / "traj.db")
    monkeypatch.setattr(ts, "get_trajectory_store", lambda: store)
    hooks.register(hooks.RECORD_TRAJECTORY_EVENT, ts.record_event)

    seen_turn: dict[str, str] = {}

    async def fake_scoped(run_arg, **kwargs):
        seen_turn["id"] = current_turn_id.get()
        record_experience_event(run.child_session_key, "ptc", "prefill", True)
        # record_event schedules the append on the running loop; wait until the
        # background write is visible instead of racing a fixed sleep.
        for _ in range(200):
            if await store.read(run.child_session_key):
                break
            await asyncio.sleep(0.025)

    monkeypatch.setattr(lc, "_execute_subagent_scoped", fake_scoped)

    # No surrounding turn_scope at all (mirrors a channel turn with no scope).
    await lc._execute_subagent(run, "sys", "user", None, 1.0)

    # ``read(child_key)`` filters by session_id in its WHERE clause, so a
    # non-empty result already proves the row was stored under the CHILD session.
    events = await store.read(run.child_session_key)
    assert events, "child trajectory event was dropped"
    assert all(e["turn_id"] == seen_turn["id"] for e in events)
    assert all(e["turn_id"] != "PARENT-TURN" for e in events)
    # And the parent session has no rows (no cross-contamination).
    assert not await store.read(run.requester_session_key)


async def test_child_turn_counter_is_dropped_after_run(monkeypatch):
    """No per-child leak: the sequence counter is released in ``finally``."""
    run = _run()
    seen_turn: dict[str, str] = {}

    async def fake_scoped(run_arg, **kwargs):
        seen_turn["id"] = current_turn_id.get()
        assert ts.next_turn_seq(seen_turn["id"]) == 1

    monkeypatch.setattr(lc, "_execute_subagent_scoped", fake_scoped)

    await lc._execute_subagent(run, "sys", "user", None, 1.0)

    # A fresh increment starts at 1 again -> the counter was dropped.
    assert ts.next_turn_seq(seen_turn["id"]) == 1
    ts._drop_turn_seq(seen_turn["id"])  # keep the test process clean
