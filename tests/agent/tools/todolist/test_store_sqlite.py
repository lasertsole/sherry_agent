"""Unit tests for the todolist SQLite persistence layer (todos table).

The store is a module-level function API around module constants, so tests
isolate via monkeypatched ``_DB_DIR``/``_DB_PATH`` + reset once-per-process init
state (see conftest.py); the real data directory is never touched.

Coverage: replace_all/get_todos round-trip ordered by position, monotonic
todo_ids, append/insert-after, todo_id lookups/patches/removals, session
isolation, sync==async parity, empty-list clearing, field fidelity, flow
filtering, concurrent two-session writes (busy_timeout/WAL), default
degradation, replace (not append) semantics, and the no-event-loop sync path.
"""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from agent.tools.todolist.registry import store_sqlite

pytestmark = [pytest.mark.unit]


def _todo(content: str, *, position: int = 0, **overrides: object) -> dict:
    todo: dict = {"content": content, "position": position}
    todo.update(overrides)
    return todo


@pytest.mark.asyncio
async def test_replace_all_and_get_todos_roundtrip_ordered_by_position(isolated_db: Path):
    todos = [
        _todo("third", position=2),
        _todo("first", position=0),
        _todo("second", position=1),
    ]

    await store_sqlite.replace_all("sess-1", todos)
    loaded = await store_sqlite.get_todos("sess-1")

    assert [t["content"] for t in loaded] == ["first", "second", "third"]
    assert [t["position"] for t in loaded] == [0, 1, 2]
    assert [t["session_id"] for t in loaded] == ["sess-1", "sess-1", "sess-1"]


@pytest.mark.asyncio
async def test_second_session_is_isolated(isolated_db: Path):
    await store_sqlite.replace_all("sess-a", [_todo("a", position=0)])
    await store_sqlite.replace_all("sess-b", [_todo("b", position=0), _todo("b2", position=1)])

    a = await store_sqlite.get_todos("sess-a")
    b = await store_sqlite.get_todos("sess-b")

    assert [t["content"] for t in a] == ["a"]
    assert [t["content"] for t in b] == ["b", "b2"]
    assert await store_sqlite.get_todos("sess-missing") == []


@pytest.mark.asyncio
async def test_get_todos_sync_matches_async_path(isolated_db: Path):
    await store_sqlite.replace_all(
        "sess-1",
        [
            _todo("x", position=0, status="in_progress", category="deep"),
            _todo("y", position=1, flow_id="flow-1", step_id="step-1"),
        ],
    )

    async_rows = await store_sqlite.get_todos("sess-1")
    sync_rows = store_sqlite.get_todos_sync("sess-1")

    assert sync_rows == async_rows
    assert store_sqlite.get_todos_sync("sess-missing") == []


@pytest.mark.asyncio
async def test_replace_all_empty_list_clears(isolated_db: Path):
    await store_sqlite.replace_all("sess-1", [_todo("x", position=0), _todo("y", position=1)])
    assert len(await store_sqlite.get_todos("sess-1")) == 2

    await store_sqlite.replace_all("sess-1", [])

    assert await store_sqlite.get_todos("sess-1") == []
    assert store_sqlite.get_todos_sync("sess-1") == []


@pytest.mark.asyncio
async def test_status_priority_category_delegation_stored_as_given(isolated_db: Path):
    await store_sqlite.replace_all(
        "sess-1",
        [
            _todo(
                "delegated",
                position=0,
                status="completed",
                priority="high",
                category="ultrabrain",
                delegation="subagent",
                subagent_id="agent:main:subagent:child-1",
                flow_id="flow-1",
                step_id="step-2",
                plan_ref="workspace/sessions/sess-1/plans/todolist-phase1.md",
            )
        ],
    )

    row = (await store_sqlite.get_todos("sess-1"))[0]

    assert row["status"] == "completed"
    assert row["priority"] == "high"
    assert row["category"] == "ultrabrain"
    assert row["delegation"] == "subagent"
    assert row["subagent_id"] == "agent:main:subagent:child-1"
    assert row["flow_id"] == "flow-1"
    assert row["step_id"] == "step-2"
    assert row["plan_ref"] == "workspace/sessions/sess-1/plans/todolist-phase1.md"
    assert row["created_at"] is not None


@pytest.mark.asyncio
async def test_session_scoped_plan_ref_roundtrips_verbatim(isolated_db: Path):
    ref = "workspace/sessions/sess-new/plans/auth.md"

    await store_sqlite.replace_all("sess-new", [_todo("scoped", position=0, plan_ref=ref)])
    row = (await store_sqlite.get_todos("sess-new"))[0]

    assert row["plan_ref"] == ref


@pytest.mark.asyncio
async def test_omitted_fields_get_defaults(isolated_db: Path):
    await store_sqlite.replace_all("sess-1", [{"content": "bare", "position": 0}])

    row = (await store_sqlite.get_todos("sess-1"))[0]

    assert row["status"] == "pending"
    assert row["priority"] == "medium"
    assert row["category"] == "quick"
    assert row["delegation"] == "self"
    assert row["subagent_id"] is None
    assert row["flow_id"] is None
    assert row["step_id"] is None
    assert row["plan_ref"] is None


@pytest.mark.asyncio
async def test_get_todos_by_flow_filters(isolated_db: Path):
    await store_sqlite.replace_all(
        "sess-1",
        [
            _todo("a", position=0, flow_id="flow-1", step_id="step-1"),
            _todo("b", position=1, flow_id="flow-1", step_id="step-2"),
            _todo("c", position=2, flow_id="flow-2"),
            _todo("d", position=3),
        ],
    )

    linked = await store_sqlite.get_todos_by_flow("sess-1", "flow-1")

    assert [t["content"] for t in linked] == ["a", "b"]
    assert [t["step_id"] for t in linked] == ["step-1", "step-2"]
    assert await store_sqlite.get_todos_by_flow("sess-1", "no-such-flow") == []
    # Flow filtering is session-scoped: the same flow id under another session is invisible.
    await store_sqlite.replace_all("sess-2", [_todo("e", position=0, flow_id="flow-1")])
    assert [t["content"] for t in await store_sqlite.get_todos_by_flow("sess-1", "flow-1")] == [
        "a",
        "b",
    ]


@pytest.mark.asyncio
async def test_replace_all_replaces_previous_not_appends(isolated_db: Path):
    await store_sqlite.replace_all("sess-1", [_todo("old", position=0), _todo("old2", position=1)])

    await store_sqlite.replace_all("sess-1", [_todo("new", position=0)])

    loaded = await store_sqlite.get_todos("sess-1")
    assert [t["content"] for t in loaded] == ["new"]
    assert len(loaded) == 1


@pytest.mark.asyncio
async def test_replace_all_assigns_monotonic_todo_ids(isolated_db: Path):
    await store_sqlite.replace_all(
        "sess-1", [_todo("first", position=0), _todo("second", position=1)]
    )
    first = await store_sqlite.get_todos("sess-1")
    assert [t["todo_id"] for t in first] == [1, 2]

    await store_sqlite.replace_all("sess-1", [_todo("rewritten", position=0)])

    second = await store_sqlite.get_todos("sess-1")
    assert [t["todo_id"] for t in second] == [3]


@pytest.mark.asyncio
async def test_append_todo_assigns_todo_id_and_tail_position(isolated_db: Path):
    await store_sqlite.append_todo("sess-1", _todo("first"))
    await store_sqlite.append_todo("sess-1", _todo("second"))

    rows = await store_sqlite.get_todos("sess-1")

    assert [(t["content"], t["position"], t["todo_id"]) for t in rows] == [
        ("first", 0, 1),
        ("second", 1, 2),
    ]


@pytest.mark.asyncio
async def test_add_todo_appends_or_inserts_after_a_stable_id(isolated_db: Path):
    await store_sqlite.replace_all(
        "sess-1",
        [_todo("a", position=0), _todo("b", position=1), _todo("c", position=2)],
    )

    inserted = await store_sqlite.add_todo("sess-1", _todo("x"), after_todo_id=1)
    appended = await store_sqlite.add_todo("sess-1", _todo("z"))

    assert inserted is not None
    assert inserted["todo_id"] == 4
    assert inserted["position"] == 1
    assert appended is not None and appended["todo_id"] == 5 and appended["position"] == 4

    rows = await store_sqlite.get_todos("sess-1")
    assert [(t["content"], t["position"], t["todo_id"]) for t in rows] == [
        ("a", 0, 1),
        ("x", 1, 4),
        ("b", 2, 2),
        ("c", 3, 3),
        ("z", 4, 5),
    ]


@pytest.mark.asyncio
async def test_add_todo_returns_none_for_an_unknown_anchor(isolated_db: Path):
    await store_sqlite.replace_all("sess-1", [_todo("a", position=0)])

    assert await store_sqlite.add_todo("sess-1", _todo("x"), after_todo_id=99) is None
    assert [t["content"] for t in await store_sqlite.get_todos("sess-1")] == ["a"]


@pytest.mark.asyncio
async def test_get_patch_remove_and_flow_binding_by_todo_id(isolated_db: Path):
    await store_sqlite.replace_all(
        "sess-1", [_todo("a", position=0, flow_id="flow-1", step_id="step-1")]
    )

    fetched = await store_sqlite.get_todo_by_id("sess-1", 1)
    assert fetched is not None and fetched["content"] == "a"

    patched = await store_sqlite.patch_todo_by_id(
        "sess-1", 1, content="a2", status="in_progress", priority="high", category="deep"
    )
    assert patched is not None
    assert patched["content"] == "a2"
    assert patched["status"] == "in_progress"
    assert patched["priority"] == "high"
    assert patched["category"] == "deep"
    assert patched["flow_id"] == "flow-1" and patched["step_id"] == "step-1"

    rebound = await store_sqlite.set_todo_flow_id_by_id("sess-1", 1, "flow-2")
    assert rebound is not None and rebound["flow_id"] == "flow-2"

    removed = await store_sqlite.remove_todo_by_id("sess-1", 1)
    assert removed is not None and removed["content"] == "a2"
    assert await store_sqlite.get_todo_by_id("sess-1", 1) is None
    assert await store_sqlite.get_todos("sess-1") == []


@pytest.mark.asyncio
async def test_missing_content_rejected(isolated_db: Path):
    with pytest.raises(ValueError):
        await store_sqlite.replace_all("sess-1", [{"position": 0}])


@pytest.mark.asyncio
async def test_concurrent_two_session_writes_do_not_lock(isolated_db: Path):
    """Two sessions writing concurrently must wait on busy_timeout, never raise
    ``sqlite3.OperationalError: database is locked``."""

    async def write(session: str) -> None:
        for round_no in range(5):
            await store_sqlite.replace_all(
                session,
                [_todo(f"{session}-{round_no}-{i}", position=i) for i in range(10)],
            )

    results = await asyncio.gather(write("sess-a"), write("sess-b"), return_exceptions=True)

    failures = [r for r in results if isinstance(r, BaseException)]
    assert not failures, failures

    a = await store_sqlite.get_todos("sess-a")
    b = await store_sqlite.get_todos("sess-b")
    assert [t["content"] for t in a] == [f"sess-a-4-{i}" for i in range(10)]
    assert [t["content"] for t in b] == [f"sess-b-4-{i}" for i in range(10)]


@pytest.mark.asyncio
async def test_concurrent_add_todos_never_collide_on_todo_id_or_position(isolated_db: Path):
    """Concurrent appends must allocate distinct ids/positions.

    Regression for the GIC run: ``add_todo`` read ``MAX(todo_id)`` and
    ``MAX(position)`` outside a write transaction, so two concurrent inserts
    (a model ``todo(action="add")`` overlapping the TaskFlow GC-root bind or a
    second parallel tool call) computed the same id and one raised
    ``UNIQUE constraint failed: todos.session_id, todos.todo_id`` — which also
    surfaced as ``TaskFlow ... collected (todo_bind_failed)``.
    """
    await store_sqlite.replace_all("sess-1", [_todo("seed", position=0)])

    results = await asyncio.gather(
        *[store_sqlite.add_todo("sess-1", _todo(f"item-{i}")) for i in range(12)],
        return_exceptions=True,
    )

    failures = [r for r in results if isinstance(r, BaseException)]
    assert not failures, failures

    rows = await store_sqlite.get_todos("sess-1")
    assert len(rows) == 13
    assert len({t["todo_id"] for t in rows}) == 13
    assert len({t["position"] for t in rows}) == 13
    assert sorted(t["content"] for t in rows) == sorted(["seed", *(f"item-{i}" for i in range(12))])


@pytest.mark.asyncio
async def test_wal_journal_mode_is_enabled(isolated_db: Path):
    import aiosqlite

    await store_sqlite.replace_all("sess-1", [_todo("x", position=0)])

    async with aiosqlite.connect(isolated_db) as db:
        async with db.execute("PRAGMA journal_mode") as cursor:
            row = await cursor.fetchone()
    assert row is not None
    assert str(row[0]).lower() == "wal"


def test_get_todos_sync_without_event_loop(isolated_db: Path):
    """The stdlib sqlite3 sync path works with no running event loop."""

    async def _setup() -> None:
        await store_sqlite.replace_all("sess-sync", [_todo("sync", position=0)])

    asyncio.run(_setup())

    rows = store_sqlite.get_todos_sync("sess-sync")
    assert [t["content"] for t in rows] == ["sync"]
    assert rows[0]["status"] == "pending"


def test_created_schema_columns_and_types_unchanged(isolated_db: Path):
    """DDL equivalence guard: sharing the base class must not alter the table."""

    async def _setup() -> None:
        await store_sqlite.replace_all("sess-ddl", [_todo("x", position=0)])

    asyncio.run(_setup())

    conn = sqlite3.connect(isolated_db)
    try:
        info = conn.execute(f"PRAGMA table_info({store_sqlite.TABLE_NAME})").fetchall()
    finally:
        conn.close()

    assert {row[1]: row[2] for row in info} == {
        "session_id": "TEXT",
        "content": "TEXT",
        "status": "TEXT",
        "priority": "TEXT",
        "position": "INTEGER",
        "category": "TEXT",
        "delegation": "TEXT",
        "subagent_id": "TEXT",
        "flow_id": "TEXT",
        "step_id": "TEXT",
        "plan_ref": "TEXT",
        "metadata": "TEXT",
        "notes": "TEXT",
        "created_at": "TIMESTAMP",
        "todo_id": "INTEGER",
    }


def test_an_old_database_gains_the_additive_columns(isolated_db: Path, monkeypatch):
    """A todos.db created before the verify feature keeps its rows and gains columns."""
    conn = sqlite3.connect(isolated_db)
    try:
        conn.execute(
            """
            CREATE TABLE todos (
                session_id TEXT NOT NULL,
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                priority TEXT NOT NULL DEFAULT 'medium',
                position INTEGER NOT NULL,
                category TEXT NOT NULL DEFAULT 'quick',
                delegation TEXT NOT NULL DEFAULT 'self',
                subagent_id TEXT,
                flow_id TEXT,
                step_id TEXT,
                plan_ref TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                todo_id INTEGER NOT NULL,
                PRIMARY KEY (session_id, position)
            )
            """
        )
        conn.execute(
            "INSERT INTO todos (session_id, content, position, todo_id) VALUES (?, ?, ?, ?)",
            ("old-session", "legacy row", 0, 1),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(store_sqlite, "_columns_ready", False)
    monkeypatch.setattr(store_sqlite, "_columns_ready_sync", False)

    async def _read() -> list[dict]:
        await store_sqlite.ensure_db()
        return await store_sqlite.get_todos("old-session")

    rows = asyncio.run(_read())

    assert [t["content"] for t in rows] == ["legacy row"]
    assert rows[0]["metadata"] == {}
    assert rows[0]["notes"] is None
    conn = sqlite3.connect(isolated_db)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(todos)")}
    finally:
        conn.close()
    assert {"metadata", "notes"} <= columns


@pytest.mark.asyncio
async def test_delete_todos_by_session_purges_matching_pending_injections(isolated_db: Path):
    from agent.tools.subagent.registry.pending_injections import (
        PendingInjection,
        PendingInjectionStore,
    )

    await store_sqlite.replace_all("sess-a", [{"content": "a", "status": "pending"}])
    await store_sqlite.replace_all("sess-b", [{"content": "b", "status": "pending"}])
    pending = PendingInjectionStore()
    await pending.enqueue(
        PendingInjection(run_id="run-a", requester_session_key="sess-a", content="a")
    )
    await pending.mark_consumed("run-a")
    await pending.enqueue(
        PendingInjection(run_id="run-b", requester_session_key="sess-b", content="b")
    )

    deleted = await store_sqlite.delete_todos_by_session("sess-a")

    assert deleted == 1
    assert await pending.get("run-a") is None
    assert await pending.get("run-b") is not None
