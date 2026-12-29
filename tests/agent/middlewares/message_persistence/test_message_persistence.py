"""Unit tests for per-model-boundary message persistence.

Locks the new persistence timing: ``MessagePersistenceMiddleware.after_model`` /
``aafter_model`` flush every new graph-state message (human / ai / tool) into
MesMemory at each model boundary, write-once via ``persisted_message_ids``.

Coverage:

- each message lands exactly once across a full human -> ai(tool_call) -> tool
  -> ai round;
- three consecutive boundaries only grow the row count by the new messages
  (state accumulation never rewrites an already-persisted message);
- process-restart replay (in-process ``_db_persisted`` markers cleared) adds no
  row — the persistent watermark filters it;
- sync and async hooks cover the same key cases;
- missing/blank ``session_id`` skips without writing or raising;
- HITL-denied tool calls keep their re-attached pair in the stored rows;
- filter semantics: ``_db_persisted`` / ``lc_source == "summarization"`` /
  non human|ai|tool messages are not persisted.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any, as_state


import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from agent.middlewares.message_persistence import core as mp_core
from agent.middlewares.message_persistence import MessagePersistenceMiddleware
from context_engine.store import core as store_core
from context_engine.store.core import get_history_by_turn_page

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


def _state(session_id: str, messages: list) -> dict:
    return {"session_id": session_id, "messages": list(messages)}


async def _run_boundary(
    middleware: MessagePersistenceMiddleware, state: dict, *, sync: bool
) -> None:
    if sync:
        assert middleware.after_model(as_state(state), None) is None
    else:
        assert await middleware.aafter_model(as_state(state), None) is None


def _one_round() -> list:
    return [
        HumanMessage(content="hello", id="h1"),
        AIMessage(
            content="let me check",
            id="a1",
            tool_calls=[
                {
                    "name": "terminal",
                    "args": {"command": "ls"},
                    "id": "c1",
                    "type": "tool_call",
                }
            ],
        ),
        ToolMessage(content="file list", name="terminal", tool_call_id="c1", id="t1"),
        AIMessage(content="all done", id="a2"),
    ]


def _row_count(session_id: str) -> int:
    row = (
        as_any(store_core._db)
        .execute("SELECT COUNT(*) FROM messages WHERE session_id = ?", (session_id,))
        .fetchone()
    )
    return int(row[0])


def _watermark_count(session_id: str) -> int:
    row = (
        as_any(store_core._db)
        .execute("SELECT COUNT(*) FROM persisted_message_ids WHERE session_id = ?", (session_id,))
        .fetchone()
    )
    return int(row[0])


def _contents(session_id: str) -> list[str]:
    rows = get_history_by_turn_page(session_id, turn_page_size=1000)
    return sorted(str(row["content"]) for row in rows)


def _clear_persisted_markers(messages: list) -> None:
    """Simulate a restart: checkpoint-deserialized messages lose the marker."""
    for message in messages:
        message.additional_kwargs.pop(store_core._DB_PERSISTED_KEY, None)


class TestExactlyOnce:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
    async def test_full_round_writes_each_message_once(self, isolated_db, sid, sync):
        middleware = MessagePersistenceMiddleware()
        messages = _one_round()

        # Given three model boundaries seeing the accumulating state:
        # human -> ai(tool_call) | tool -> ai
        await _run_boundary(middleware, _state(sid, messages[:2]), sync=sync)
        await _run_boundary(middleware, _state(sid, messages[:3]), sync=sync)
        await _run_boundary(middleware, _state(sid, messages), sync=sync)

        # Then all four messages are stored exactly once each.
        assert _row_count(sid) == 4
        assert _contents(sid) == [
            "all done",
            "file list",
            "hello",
            "let me check",
        ]


class TestAcrossBoundaries:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
    async def test_row_count_grows_only_with_new_messages(self, isolated_db, sid, sync):
        middleware = MessagePersistenceMiddleware()
        messages = _one_round()

        await _run_boundary(middleware, _state(sid, messages[:2]), sync=sync)
        assert _row_count(sid) == 2

        # Same boundary replayed: the in-process markers keep it at 2 rows.
        await _run_boundary(middleware, _state(sid, messages[:2]), sync=sync)
        assert _row_count(sid) == 2

        await _run_boundary(middleware, _state(sid, messages[:3]), sync=sync)
        assert _row_count(sid) == 3

        await _run_boundary(middleware, _state(sid, messages), sync=sync)
        await _run_boundary(middleware, _state(sid, messages), sync=sync)
        assert _row_count(sid) == 4


class TestRestartReplay:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
    async def test_replay_after_marker_loss_adds_no_row(self, isolated_db, sid, sync):
        middleware = MessagePersistenceMiddleware()
        messages = _one_round()

        await _run_boundary(middleware, _state(sid, messages), sync=sync)
        rows_after_first = _row_count(sid)
        watermark_after_first = _watermark_count(sid)
        assert rows_after_first == 4
        assert watermark_after_first == 4

        # Given a restart: in-process markers are gone, the checkpoint state
        # still carries the same message objects (same ids).
        _clear_persisted_markers(messages)

        # When the same boundary replays.
        await _run_boundary(middleware, _state(sid, messages), sync=sync)

        # Then the persistent watermark filters everything out.
        assert _row_count(sid) == rows_after_first
        assert _watermark_count(sid) == watermark_after_first


class TestNoSessionId:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
    async def test_missing_or_blank_session_id_skips_silently(
        self, isolated_db, sid, monkeypatch, sync
    ):
        calls: list[tuple[str, list]] = []

        async def _spy_add_async(session_id: str, messages: list) -> None:
            calls.append((session_id, messages))

        def _spy_add_sync(session_id: str, messages: list) -> None:
            calls.append((session_id, messages))

        monkeypatch.setattr(mp_core, "add_messages", _spy_add_async)
        monkeypatch.setattr(mp_core, "add_messages_sync", _spy_add_sync)

        middleware = MessagePersistenceMiddleware()
        messages = _one_round()

        await _run_boundary(middleware, {"messages": list(messages)}, sync=sync)
        await _run_boundary(
            middleware, {"session_id": "   ", "messages": list(messages)}, sync=sync
        )

        assert calls == []


class TestDenialPairing:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
    async def test_denied_tool_call_pair_is_re_attached(self, isolated_db, sid, sync):
        stripped_ai = AIMessage(content="let me run that", id="a-denied", tool_calls=[])
        denial = ToolMessage(
            content="User denied: nope. The user has NOT consented to this action.",
            name="terminal",
            tool_call_id="call_reject_1",
            status="error",
            id="t-denied",
        )
        state = _state(sid, [HumanMessage(content="hi", id="h-denied"), stripped_ai, denial])

        await _run_boundary(MessagePersistenceMiddleware(), state, sync=sync)

        rows = get_history_by_turn_page(sid, turn_page_size=1000)
        ai_rows = [row for row in rows if row["role"] == "ai"]
        tool_rows = [row for row in rows if row["role"] == "tool"]
        assert len(ai_rows) == 1
        assert len(tool_rows) == 1
        assert ai_rows[0]["tool_calls"][0]["id"] == "call_reject_1"
        assert ai_rows[0]["tool_calls"][0]["name"] == "terminal"
        assert tool_rows[0]["tool_call_id"] == "call_reject_1"
        assert tool_rows[0]["tool_status"] == "error"
        # The re-attachment works on a copy — graph state stays untouched.
        assert stripped_ai.tool_calls == []


class TestFilterSemantics:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
    async def test_non_persistable_messages_are_skipped(self, isolated_db, sid, sync):
        already_flushed = AIMessage(content="already flushed", id="fm")
        already_flushed.additional_kwargs[store_core._DB_PERSISTED_KEY] = True
        messages = [
            HumanMessage(content="keep human", id="fh"),
            AIMessage(content="keep ai", id="fa"),
            AIMessage(
                content="summary ai",
                id="fs",
                additional_kwargs={"lc_source": "summarization"},
            ),
            HumanMessage(
                content="summary human",
                id="fsh",
                additional_kwargs={"lc_source": "summarization"},
            ),
            HumanMessage(
                content="inherited side-chat context",
                id="fside",
                additional_kwargs={"side_chat_context": True},
            ),
            # The injected continuation prompt: the model must see it (it lives
            # in the checkpoint) but it is not a user message.
            HumanMessage(
                content="[System: Your previous response was truncated...]",
                id="fcont",
                metadata={"internal": True, "provenance": "continuation"},
            ),
            SystemMessage(content="system", id="fsys"),
            already_flushed,
        ]

        await _run_boundary(MessagePersistenceMiddleware(), _state(sid, messages), sync=sync)

        assert _contents(sid) == ["keep ai", "keep human"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
    async def test_summary_pair_from_build_new_messages_is_skipped(self, isolated_db, sid, sync):
        """The real summary pair is an internal artifact: both halves carry
        ``lc_source`` after ``_build_new_messages``, so neither is written to
        MesMemory (before the tagging fix the human half leaked into the
        raw store)."""
        from agent.middlewares.summarization.core import Summarization

        summarization = Summarization(model=object())
        pair = summarization._build_new_messages("PAIR-PERSISTENCE-BODY-77c1")
        assert all(
            getattr(m, "additional_kwargs", {}).get("lc_source") == "summarization" for m in pair
        )

        await _run_boundary(MessagePersistenceMiddleware(), _state(sid, pair), sync=sync)

        assert _contents(sid) == []
        assert _row_count(sid) == 0


class TestAsyncPathOffload:
    """The async persist path keeps store I/O off the event loop thread.

    The watermark SELECT (inside ``_collect_candidates``) and the watermark
    UPDATE are blocking SQLite; both must run on a worker thread — like the
    batch write, which offloads inside ``add_messages``.
    """

    @pytest.mark.asyncio
    async def test_async_boundary_offloads_store_calls(self, isolated_db, monkeypatch):
        observed: dict[str, bool] = {}

        def _off_loop() -> bool:
            try:
                asyncio.get_running_loop()
                return False
            except RuntimeError:
                return True

        def spy_filter(session_id, keys):
            observed["filter_off_loop"] = _off_loop()
            return set()

        def spy_mark(session_id, keys):
            observed["mark_off_loop"] = _off_loop()

        # The batch write itself offloads inside ``add_messages`` — probe the
        # function that must run on the worker thread, not the awaiting coro.
        real_persist = store_core._persist_batch

        def probe_persist(session_id, pending):
            observed["persist_off_loop"] = _off_loop()
            return real_persist(session_id, pending)

        monkeypatch.setattr(mp_core, "filter_persisted_message_ids", spy_filter)
        monkeypatch.setattr(mp_core, "mark_message_ids_persisted", spy_mark)
        monkeypatch.setattr(store_core, "_persist_batch", probe_persist)

        await MessagePersistenceMiddleware().aafter_model(
            as_any(as_state(_state))("offload-sess", _one_round()), None
        )

        assert observed == {
            "filter_off_loop": True,
            "mark_off_loop": True,
            "persist_off_loop": True,
        }
