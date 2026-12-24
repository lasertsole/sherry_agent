"""Subagent registration of MessagePersistenceMiddleware and cleanup contract.

The child chain must persist its transcript into MesMemory like the main chain,
and deleting a child session must remove every session-scoped MesMemory row
(messages, FTS entries, watermark and derived metadata) without touching
sibling sessions.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agent.middlewares.message_persistence import MessagePersistenceMiddleware
from context_engine.store import core as store_core

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


class _FakeEventBus:
    def __init__(self) -> None:
        self.messages: list = []

    async def publish_internal(self, msg) -> None:
        self.messages.append(msg)


@pytest.fixture
def fake_event_bus(monkeypatch: pytest.MonkeyPatch) -> _FakeEventBus:
    """Capture the legacy EventBus delete signal without starting the bridge."""
    import agent.tools.subagent.session.cleanup as cleanup_mod

    bus = _FakeEventBus()
    monkeypatch.setattr(cleanup_mod, "get_event_bus", lambda: bus)
    return bus


def _messages(prefix: str) -> list:
    return [
        HumanMessage(content=f"{prefix} task", id=f"{prefix}-h1"),
        AIMessage(content=f"{prefix} answer", id=f"{prefix}-a1"),
    ]


def _count(table: str, session_id: str) -> int:
    row = (
        store_core._shared_db()
        .execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,))
        .fetchone()
    )
    return int(row[0])


def _fts_count() -> int:
    row = store_core._shared_db().execute("SELECT COUNT(*) FROM messages_fts").fetchone()
    return int(row[0])


async def _persist_child_session(middleware: MessagePersistenceMiddleware, session_id: str) -> None:
    await middleware.aafter_model(
        {"session_id": session_id, "messages": _messages(session_id)}, None
    )


def _child_persistence_middleware() -> MessagePersistenceMiddleware:
    from agent.tools.subagent.spawn.core import _build_child_middlewares

    chain = _build_child_middlewares(
        auxiliary_llm=None,
        main_llm_context_window=131_072,
    )
    matches = [m for m in chain if isinstance(m, MessagePersistenceMiddleware)]
    assert len(matches) == 1, (
        "child middleware chain must register MessagePersistenceMiddleware once"
    )
    return matches[0]


@pytest.mark.asyncio
async def test_child_chain_persists_to_mesmemory(isolated_db, sid, fake_event_bus):
    middleware = _child_persistence_middleware()
    sibling = sid + "-sibling"

    await _persist_child_session(middleware, sid)
    await _persist_child_session(middleware, sibling)

    assert _count("messages", sid) == 2
    assert _count("persisted_message_ids", sid) == 2
    assert _count("messages", sibling) == 2
    assert _fts_count() == 4


def _seed_derived_rows(session_id: str) -> int:
    """Insert session-scoped derived rows tied to the first persisted message."""
    db = store_core._shared_db()
    row = db.execute(
        "SELECT id FROM messages WHERE session_id = ? LIMIT 1", (session_id,)
    ).fetchone()
    assert row is not None
    message_id = int(row[0])
    from context_engine.embeddings.store import save_embeddings

    save_embeddings([(session_id, message_id, [0.1, 0.2], "test-embed")])
    db.execute(
        "INSERT OR REPLACE INTO session_leafs (session_id, leaf_message_id, updated_at) "
        "VALUES (?, ?, '20261224000000')",
        (session_id, message_id),
    )
    db.execute(
        "INSERT INTO compaction_checkpoints "
        "(session_id, checkpoint_seq, pre_compaction_turn, post_compaction_turn, summary_text, created_at) "
        "VALUES (?, 1, 0, 0, 'summary', '20261224000000')",
        (session_id,),
    )
    db.execute(
        "INSERT OR REPLACE INTO compression_locks "
        "(session_id, holder, acquired_at, ttl, renew_count) VALUES (?, 'h', 0, 60, 0)",
        (session_id,),
    )
    db.execute(
        "INSERT OR REPLACE INTO context_epoch "
        "(session_id, baseline, snapshot, baseline_seq, created_at, updated_at) "
        "VALUES (?, '[]', '[]', 0, '20261224000000', '20261224000000')",
        (session_id,),
    )
    db.execute(
        "INSERT INTO events (session_id, type, data, seq, created_at) "
        "VALUES (?, 'test', '{}', 0, '20261224000000')",
        (session_id,),
    )
    return message_id


@pytest.mark.asyncio
async def test_delete_subagent_session_removes_all_persisted_content(
    isolated_db, sid, fake_event_bus
):
    from agent.tools.subagent.session.cleanup import (
        delete_subagent_session_for_cleanup,
    )

    middleware = _child_persistence_middleware()
    sibling = sid + "-sibling"
    await _persist_child_session(middleware, sid)
    await _persist_child_session(middleware, sibling)
    _seed_derived_rows(sid)
    _seed_derived_rows(sibling)
    assert _fts_count() == 4

    await delete_subagent_session_for_cleanup(sid)

    for table in (
        "messages",
        "persisted_message_ids",
        "message_embeddings",
        "session_leafs",
        "compaction_checkpoints",
        "compression_locks",
        "context_epoch",
        "events",
    ):
        assert _count(table, sid) == 0, table
    # Both FTS indexes are kept in sync by the messages DELETE triggers.
    assert _fts_count() == 2
    # Sibling session is untouched.
    for table in (
        "messages",
        "persisted_message_ids",
        "message_embeddings",
        "session_leafs",
        "compaction_checkpoints",
        "compression_locks",
        "context_epoch",
        "events",
    ):
        assert _count(table, sibling) > 0, table
    assert len(fake_event_bus.messages) == 1
    assert fake_event_bus.messages[0].metadata.get("injected_event") == "session_delete"


@pytest.mark.asyncio
async def test_finalize_cleanup_deletes_persisted_child_rows(
    isolated_db, sid, fake_event_bus, monkeypatch, tmp_path
):
    import agent.tools.subagent.registry.lifecycle as lifecycle
    from agent.tools.subagent.types.registry import SubagentRunRecord
    from config import path as config_path

    monkeypatch.setattr(config_path, "APP_HOME", tmp_path)
    middleware = _child_persistence_middleware()
    sibling = sid + "-sibling"
    await _persist_child_session(middleware, sid)
    await _persist_child_session(middleware, sibling)
    _seed_derived_rows(sid)

    run = SubagentRunRecord(
        run_id="run-persist-cleanup",
        child_session_key=sid,
        requester_session_key="agent:main:session:parent",
        task="cleanup",
        cleanup="delete",
    )
    monkeypatch.setattr(lifecycle, "get_run", lambda _rid: run)
    monkeypatch.setattr("agent.tools.subagent.registry.update_run", lambda *args, **kwargs: None)

    await lifecycle._finalize_cleanup(run, "delivered")

    for table in (
        "messages",
        "persisted_message_ids",
        "message_embeddings",
        "session_leafs",
        "compaction_checkpoints",
        "compression_locks",
        "context_epoch",
        "events",
    ):
        assert _count(table, sid) == 0, table
    assert _count("messages", sibling) == 2
    assert _fts_count() == 2


@pytest.mark.asyncio
async def test_rollback_spawn_deletes_persisted_child_rows(
    isolated_db, sid, fake_event_bus, monkeypatch, tmp_path
):
    import agent.tools.subagent.spawn.lifecycle as spawn_lifecycle
    from config import path as config_path

    monkeypatch.setattr(config_path, "APP_HOME", tmp_path)
    middleware = _child_persistence_middleware()
    await _persist_child_session(middleware, sid)
    _seed_derived_rows(sid)

    await spawn_lifecycle._rollback_spawn(sid, None, None, None)

    assert _count("messages", sid) == 0
    assert _count("persisted_message_ids", sid) == 0
    assert _count("message_embeddings", sid) == 0
    assert _count("session_leafs", sid) == 0
    assert _fts_count() == 0
