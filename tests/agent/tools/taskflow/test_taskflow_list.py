"""Behavior tests for taskflow_list: the cross-session task board.

The tool is the global counterpart of taskflow_summary: it deliberately ignores
session/channel scoping and lists every flow in the registry, delegating to
``store_sqlite.get_all_flows_sync(status_filter)``.

Rendered table columns: flow_id, status, description (40 chars), steps
done/total, creator_session_key (16 chars), and a best-effort last-activity
timestamp. The schema has no ``updated_at`` column (migration-free,
mirroring idle detection), so the tool derives the newest persisted state timestamp
(step.dispatched_at / result.injected_at / wait.set_at) and renders ``-`` when
the flow carries none.

Tests seed flows directly in the store (no dispatch pipeline), so the board
formatter and the sync query are exercised in isolation.
"""

from agent.tools.taskflow.tools._shared import tool_coroutine
import asyncio
import sqlite3
from pathlib import Path

import pytest

from agent.tools.taskflow.config import TaskFlowStatus
from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools.taskflow_list import taskflow_list

_SESSION = "session-test"

pytestmark = [pytest.mark.unit]


def _state(
    description: str,
    *,
    creator: str = "",
    steps: list[dict] | None = None,
    results: list[dict] | None = None,
) -> dict:
    state: dict = {
        "description": description,
        "steps": list(steps or []),
        "results": list(results or []),
    }
    if creator:
        state["creator_session_key"] = creator
    return state


def _step(step_id: str, status: str, *, dispatched_at: float | None = None) -> dict:
    step: dict = {
        "step_id": step_id,
        "task": f"task {step_id}",
        "depends_on": [],
        "status": status,
    }
    if dispatched_at is not None:
        step["dispatched_at"] = dispatched_at
    return step


# ---------------------------------------------------------------------------
# Tool rendering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_empty_registry(isolated_db: Path):
    out = await tool_coroutine(taskflow_list)(
        session_id=_SESSION,
    )

    assert out == "No task flows found"


@pytest.mark.asyncio
async def test_list_active_flows_renders_one_row_each(isolated_db: Path):
    await store_sqlite.create_flow(
        "flow-a",
        _state(
            "deploy the service",
            creator="session-aaaaaaaaaaaa",
            steps=[
                _step("step-1", "done", dispatched_at=1000.0),
                _step("step-2", "done", dispatched_at=2000.0),
            ],
        ),
        session_id=_SESSION,
    )
    await store_sqlite.create_flow(
        "flow-b",
        _state(
            "run the test suite", creator="session-bbbbbbbbbbbb", steps=[_step("step-1", "done")]
        ),
        session_id=_SESSION,
    )
    await store_sqlite.update_flow("flow-b", 1, session_id=_SESSION, wait={"reason": "bump"})
    await store_sqlite.create_flow(
        "flow-c",
        _state("summarise findings"),
        session_id=_SESSION,
        status=TaskFlowStatus.WAITING.value,
    )
    await store_sqlite.update_flow("flow-c", 1, session_id=_SESSION, wait={"reason": "bump"})
    await store_sqlite.update_flow("flow-c", 2, session_id=_SESSION, wait={"reason": "bump again"})

    out = await tool_coroutine(taskflow_list)(
        session_id=_SESSION,
    )

    rows = [line for line in out.splitlines() if line.startswith("flow-")]
    assert len(rows) == 3
    # ORDER BY expected_revision DESC: newest activity first.
    assert [row.split("|")[0].strip() for row in rows] == ["flow-c", "flow-b", "flow-a"]
    assert "running" in out
    assert "waiting" in out
    assert "2/2" in out
    assert "1/1" in out
    assert "0/0" in out
    assert "session-aaaaaaaa" in out
    assert "session-bbbbbbbb" in out


@pytest.mark.asyncio
async def test_list_default_excludes_terminal(isolated_db: Path):
    await store_sqlite.create_flow("flow-live", _state("still open"), session_id=_SESSION)
    await store_sqlite.create_flow(
        "flow-done", _state("finished"), session_id=_SESSION, status=TaskFlowStatus.DONE.value
    )

    out = await tool_coroutine(taskflow_list)(
        session_id=_SESSION,
    )

    assert "flow-live" in out
    assert "flow-done" not in out


@pytest.mark.asyncio
async def test_list_all_includes_terminal(isolated_db: Path):
    await store_sqlite.create_flow("flow-live", _state("still open"), session_id=_SESSION)
    await store_sqlite.create_flow(
        "flow-done", _state("finished"), session_id=_SESSION, status=TaskFlowStatus.DONE.value
    )

    out = await tool_coroutine(taskflow_list)(session_id=_SESSION, status_filter="all")

    assert "flow-live" in out
    assert "flow-done" in out
    assert "done" in out


@pytest.mark.asyncio
async def test_list_specific_status_filter(isolated_db: Path):
    await store_sqlite.create_flow(
        "flow-w", _state("waiting one"), session_id=_SESSION, status=TaskFlowStatus.WAITING.value
    )
    await store_sqlite.create_flow("flow-r", _state("running one"), session_id=_SESSION)

    out = await tool_coroutine(taskflow_list)(session_id=_SESSION, status_filter="waiting")

    assert "flow-w" in out
    assert "flow-r" not in out


@pytest.mark.asyncio
async def test_list_truncates_description_and_creator(isolated_db: Path):
    long_description = "d" * 60
    long_creator = "agent:main:session:1234567890"
    await store_sqlite.create_flow(
        "flow-long", _state(long_description, creator=long_creator), session_id=_SESSION
    )

    out = await tool_coroutine(taskflow_list)(
        session_id=_SESSION,
    )

    assert long_description not in out
    assert "d" * 40 in out
    assert long_creator not in out
    assert long_creator[:16] in out


@pytest.mark.asyncio
async def test_list_renders_updated_at_and_dash_when_absent(isolated_db: Path):
    await store_sqlite.create_flow(
        "flow-stamped",
        _state(
            "has activity",
            steps=[_step("step-1", "done", dispatched_at=1000.0)],
            results=[{"child_session_key": "child-1", "result": "R1", "injected_at": 2000.0}],
        ),
        session_id=_SESSION,
    )
    await store_sqlite.create_flow("flow-bare", _state("no timestamps"), session_id=_SESSION)
    # The activity clock is now a column. Pin the stamped row to its state
    # timestamp and make the bare row genuinely clock-less, so this test still
    # pins both the stamp choice and the "-" fallback. Finish the sync schema
    # init FIRST, or its one-time NULL backfill would immediately refill the
    # bare row.
    store_sqlite._ensure_tables_sync()
    conn = sqlite3.connect(isolated_db)
    try:
        conn.execute("UPDATE task_flows SET updated_at = 2000.0 WHERE flow_id = 'flow-stamped'")
        conn.execute("UPDATE task_flows SET updated_at = NULL WHERE flow_id = 'flow-bare'")
        conn.commit()
    finally:
        conn.close()

    out = await tool_coroutine(taskflow_list)(
        session_id=_SESSION,
    )

    stamped_row = next(line for line in out.splitlines() if line.startswith("flow-stamped"))
    bare_row = next(line for line in out.splitlines() if line.startswith("flow-bare"))
    # 2000 epoch seconds = 1970-01-01 00:33:20 UTC (the newest of the two).
    assert stamped_row.rstrip().endswith("1970-01-01 00:33:20")
    assert bare_row.rstrip().endswith("-")


@pytest.mark.asyncio
async def test_list_fail_open_on_db_error(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    """A failing sync init/read must render the empty-board text, not raise."""

    def _boom() -> None:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(store_sqlite, "_ensure_tables_sync", _boom)

    out = await tool_coroutine(taskflow_list)(
        session_id=_SESSION,
    )

    assert out == "No task flows found"


# ---------------------------------------------------------------------------
# Store query semantics (get_all_flows_sync)
# ---------------------------------------------------------------------------


def test_get_all_flows_sync_orders_by_revision_desc(isolated_db: Path):
    async def _setup() -> None:
        await store_sqlite.create_flow("flow-low", _state("low"), session_id=_SESSION)
        await store_sqlite.create_flow("flow-high", _state("high"), session_id=_SESSION)
        await store_sqlite.update_flow("flow-high", 1, session_id=_SESSION, wait={"reason": "bump"})

    asyncio.run(_setup())

    flows = store_sqlite.get_all_flows_sync(_SESSION)

    assert [flow["flow_id"] for flow in flows] == ["flow-high", "flow-low"]
    assert [flow["expected_revision"] for flow in flows] == [2, 1]


def test_get_all_flows_sync_active_all_and_specific_filters(isolated_db: Path):
    async def _setup() -> None:
        await store_sqlite.create_flow("flow-run", _state("running"), session_id=_SESSION)
        await store_sqlite.create_flow(
            "flow-wait", _state("waiting"), session_id=_SESSION, status=TaskFlowStatus.WAITING.value
        )
        await store_sqlite.update_flow("flow-wait", 1, session_id=_SESSION, wait={"reason": "bump"})
        await store_sqlite.create_flow(
            "flow-done", _state("done"), session_id=_SESSION, status=TaskFlowStatus.DONE.value
        )
        await store_sqlite.update_flow("flow-done", 1, session_id=_SESSION, wait={"reason": "bump"})
        await store_sqlite.update_flow(
            "flow-done", 2, session_id=_SESSION, wait={"reason": "bump again"}
        )

    asyncio.run(_setup())

    assert [flow["flow_id"] for flow in store_sqlite.get_all_flows_sync(_SESSION, "active")] == [
        "flow-wait",
        "flow-run",
    ]
    assert [flow["flow_id"] for flow in store_sqlite.get_all_flows_sync(_SESSION, "all")] == [
        "flow-done",
        "flow-wait",
        "flow-run",
    ]
    assert [flow["flow_id"] for flow in store_sqlite.get_all_flows_sync(_SESSION, "done")] == [
        "flow-done"
    ]


def test_get_all_flows_sync_fail_open(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    def _boom() -> None:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(store_sqlite, "_ensure_tables_sync", _boom)

    assert store_sqlite.get_all_flows_sync(_SESSION) == []
    assert store_sqlite.get_all_flows_sync(_SESSION, "all") == []
