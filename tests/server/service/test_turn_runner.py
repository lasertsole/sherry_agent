"""Task 7 unit tests for the TurnRunner drain orchestrator.

Contract under test (server/service/stream/turn_runner.py, does not exist yet — RED):

- ``on_turn_finished(session_id, claim_row_id=None)``:
  1. marks the given CLAIMED row DELIVERED (best effort, never raises),
  2. then starts a single-flight per-session drain of remaining rows.
- Drain loop: claim_next → empty→exit → route by reply_target (ws/channel)
  → execute → mark_terminal → loop. One failing row = FAILED + error frame +
  continue (never crashes the drain). Channel rows need an executor registered
  under the "channel" route, otherwise FAILED + warning + continue.
- A drain must defer while a foreign CLAIMED row (a live, not-yet-finished
  turn) exists, and pick the row up when that turn finishes.
- Single-flight: concurrent on_turn_finished calls must produce exactly ONE
  drain task per session.
- WsTurnExecutor: adopts the live inline turn's task when present, otherwise
  drives async_generate itself; forwards chunk/done frames to the session
  socket; sets hitl_pending on hitl_request; a cancelled child leaves the drain
  FIFO-clean by VOIDing its row; cancelling the EXECUTOR cancels the driven
  child first so no turn outlives its executor.
- Seams (patch points): ``iqs.get_default_queue``, ``turn_runner.get_registry``,
  ``turn_runner.get_websocket_by_session_id``, ``turn_runner._get_active_tasks``,
  ``turn_runner.async_generate``, ``turn_runner.get_pending_interrupt``,
  ``turn_runner.set_hitl_pending``, ``turn_runner._DRAIN_TASKS``,
  ``turn_runner._OUTBOUND_ROUTERS`` / ``register_outbound_router``.
"""

import asyncio
import contextlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from loguru import logger

from server.queue.user_input_queue import (
    UserInputQueue,
)
from server.service.stream import input_queue as iqs

pytestmark = pytest.mark.unit


def _tr():
    import server.service.stream.turn_runner as turn_runner  # noqa: PLC0415

    return turn_runner


class FakeSocket:
    """WS double — send_text MUST be a real coroutine (T8 lesson)."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_text(self, raw: str) -> None:
        self.frames.append(json.loads(raw))


class RecordingExecutor:
    """TurnExecutor double recording (session_id, text, source, reply_target)."""

    def __init__(
        self, *, fail_texts: set[str] | None = None, gate: asyncio.Event | None = None
    ) -> None:
        self.calls: list[tuple[str, str, str, str | None]] = []
        self.fail_texts = fail_texts or set()
        self.gate = gate

    async def execute(
        self, session_id: str, message: str, source: str, reply_target: str | None
    ) -> None:
        self.calls.append((session_id, message, source, reply_target))
        if message in self.fail_texts:
            raise RuntimeError(f"boom: {message}")
        if self.gate is not None:
            await self.gate.wait()


def _payload(text: str) -> str:
    return json.dumps({"text": text, "image_base64_list": []}, ensure_ascii=False)


async def _enqueue(
    store: UserInputQueue, session_id: str, text: str, *, reply_target: str | None = None
):
    """enqueue() returns (row, position); tests only need the row."""
    row, _position = await store.enqueue(
        session_id, _payload(text), "user", reply_target=reply_target
    )
    return row


def _status_of(store: UserInputQueue, row_id: str) -> str | None:
    conn = sqlite3.connect(store._db_path)  # noqa: SLF001
    try:
        cur = conn.execute("SELECT status FROM user_input_queue WHERE id = ?", (row_id,))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        conn.close()


async def _wait_until(pred, timeout: float = 5.0, what: str = "condition") -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pred():
        if loop.time() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        await asyncio.sleep(0.02)


@pytest.fixture
def env(monkeypatch, tmp_path: Path):
    tr = _tr()
    store = UserInputQueue(db_path=tmp_path / "subagent_registry.db")
    registry = iqs.TurnExecutorRegistry()
    sockets: dict[str, FakeSocket] = {}
    active_tasks: dict[str, asyncio.Task] = {}
    hitl_sets: list[tuple[str, bool]] = []

    monkeypatch.setattr(iqs, "get_default_queue", lambda: store)
    monkeypatch.setattr(tr, "get_registry", lambda: registry)
    monkeypatch.setattr(
        tr, "get_websocket_by_session_id", lambda session_id: sockets.get(session_id)
    )
    import runtime.session.ws_push as ws_push

    monkeypatch.setattr(
        ws_push.relation_register,
        "get_websockets_by_session_id",
        lambda sid: [sockets[sid]] if sid in sockets else [],
    )
    monkeypatch.setattr(tr, "_get_active_tasks", lambda: active_tasks)
    monkeypatch.setattr(tr, "get_pending_interrupt", _noop_pending_interrupt)
    monkeypatch.setattr(
        tr, "set_hitl_pending", lambda session_id, value: hitl_sets.append((session_id, value))
    )

    return SimpleNamespace(
        tr=tr,
        store=store,
        registry=registry,
        sockets=sockets,
        active_tasks=active_tasks,
        hitl_sets=hitl_sets,
    )


@pytest.fixture(autouse=True)
def _reset_runner_state():
    tr = _tr()
    tr._DRAIN_TASKS.clear()
    tr._OUTBOUND_ROUTERS.clear()
    iqs._SESSION_LOCKS.clear()
    yield
    for task in list(tr._DRAIN_TASKS.values()):
        task.cancel()
    tr._DRAIN_TASKS.clear()
    tr._OUTBOUND_ROUTERS.clear()
    iqs._SESSION_LOCKS.clear()


async def _noop_pending_interrupt(session_id: str) -> dict[str, Any] | None:
    return None


# ---------------------------------------------------------------------------
# Drain loop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_turn_finished_marks_claimed_row_and_drains_one_queued(env):
    """on_turn_finished marks the given CLAIMED row DELIVERED, then drains."""
    tr, store, registry = env.tr, env.store, env.registry
    r0 = await store.insert_claimed("s1", _payload("first"), "user")
    r1 = await _enqueue(store, "s1", "second")
    executor = RecordingExecutor()
    registry.register("ws", executor)

    await tr.on_turn_finished("s1", claim_row_ids=r0.id)

    await _wait_until(lambda: _status_of(store, r1.id) == "DELIVERED", what="queued row drained")
    assert _status_of(store, r0.id) == "DELIVERED", "given CLAIMED row must be marked DELIVERED"
    assert executor.calls == [("s1", "second", "user", None)], "only the queued row must execute"
    await _wait_until(lambda: tr._DRAIN_TASKS == {}, what="drain task self-cleanup")


@pytest.mark.asyncio
async def test_on_turn_finished_surfaces_path_guard_denials(env, monkeypatch):
    """B-class #9A: a turn's PathGuard rejections become one transient notice."""
    tr = env.tr
    monkeypatch.setattr(tr, "is_hitl_pending", lambda session_id: False)
    from agent.middlewares.path_guard import clear_denials, record_denial
    import runtime.session.system_notice as sn

    notices: list[dict[str, Any]] = []

    async def _push(session_id, *, title, content, level, source):
        notices.append(
            {
                "session_id": session_id,
                "title": title,
                "content": content,
                "level": level,
                "source": source,
            }
        )

    monkeypatch.setattr(sn, "push_system_notice", _push)
    clear_denials("s-pg")
    record_denial("s-pg", "/etc/passwd")
    record_denial("s-pg", "/etc/shadow")
    try:
        await tr.on_turn_finished("s-pg")
        await _wait_until(lambda: bool(notices), what="PathGuard notice")
    finally:
        clear_denials("s-pg")

    assert len(notices) == 1
    assert notices[0]["source"] == "path_guard"
    assert notices[0]["level"] == "warning"
    assert "2" in notices[0]["content"]
    assert "/etc/passwd" in notices[0]["content"]
    assert "/etc/shadow" in notices[0]["content"]


@pytest.mark.asyncio
async def test_on_turn_finished_no_path_guard_notice_when_clean(env, monkeypatch):
    """A clean turn must not emit a notice (one dict lookup, no side effect)."""
    tr = env.tr
    monkeypatch.setattr(tr, "is_hitl_pending", lambda session_id: False)
    from agent.middlewares.path_guard import clear_denials
    import runtime.session.system_notice as sn

    notices: list[Any] = []

    async def _push(*args, **kwargs):
        notices.append((args, kwargs))

    monkeypatch.setattr(sn, "push_system_notice", _push)
    clear_denials("s-clean")
    await tr.on_turn_finished("s-clean")
    await _wait_until(lambda: tr._DRAIN_TASKS == {}, what="drain task self-cleanup")

    assert notices == []


@pytest.mark.asyncio
async def test_on_turn_finished_promotes_parked_control_choices(env, monkeypatch):
    """A mid-turn control change lands on the next turn (promoted at turn end)."""
    from server.service.session import settings as settings

    tr, store, registry = env.tr, env.store, env.registry
    monkeypatch.setattr(tr, "is_hitl_pending", lambda session_id: False)
    promoted: list[str] = []

    async def _promote(session_id: str) -> list[str]:
        promoted.append(session_id)
        return ["llm_thinking_enabled"]

    monkeypatch.setattr(tr, "promote_pending_settings", _promote)
    r0 = await store.insert_claimed("s1", _payload("first"), "user")
    registry.register("ws", RecordingExecutor())

    await tr.on_turn_finished("s1", claim_row_ids=r0.id)

    assert promoted == ["s1"], "the parked choice must be promoted when the turn ends"
    assert settings is not None


@pytest.mark.asyncio
async def test_hitl_wait_does_not_promote_parked_choices(env, monkeypatch):
    """A HITL suspension resumes the SAME turn: the park waits for its end."""
    tr, store, registry = env.tr, env.store, env.registry
    monkeypatch.setattr(tr, "is_hitl_pending", lambda session_id: True)
    promoted: list[str] = []

    async def _promote(session_id: str) -> list[str]:
        promoted.append(session_id)
        return ["llm_thinking_enabled"]

    monkeypatch.setattr(tr, "promote_pending_settings", _promote)
    r0 = await store.insert_claimed("s1", _payload("first"), "user")
    registry.register("ws", RecordingExecutor())

    await tr.on_turn_finished("s1", claim_row_ids=r0.id)

    assert promoted == []


@pytest.mark.asyncio
async def test_drain_executes_queued_rows_in_fifo_order(env):
    tr, store, registry = env.tr, env.store, env.registry
    rows = [await _enqueue(store, "s1", text) for text in ("a", "b", "c")]
    executor = RecordingExecutor()
    registry.register("ws", executor)

    await tr.on_turn_finished("s1")

    drain = tr._DRAIN_TASKS.get("s1")
    assert drain is not None, "a drain task must exist after on_turn_finished"
    await asyncio.wait_for(drain, timeout=10)
    assert [call[1] for call in executor.calls] == ["a", "b", "c"], "rows must run FIFO"
    assert all(_status_of(store, row.id) == "DELIVERED" for row in rows)


@pytest.mark.asyncio
async def test_drain_executes_with_no_socket_still_marks_delivered(env):
    """WS-routed row with no live socket still executes and marks DELIVERED."""
    tr, store, registry = env.tr, env.store, env.registry
    row = await _enqueue(store, "s1", "no-socket")
    executor = RecordingExecutor()
    registry.register("ws", executor)

    await tr.on_turn_finished("s1")

    await _wait_until(
        lambda: _status_of(store, row.id) == "DELIVERED", what="row drained without socket"
    )
    assert len(executor.calls) == 1


@pytest.mark.asyncio
async def test_drain_exits_cleanly_when_queue_empty(env):
    tr, store = env.tr, env.store

    await tr.on_turn_finished("s1")
    drain = tr._DRAIN_TASKS.get("s1")
    assert drain is not None, "a drain must be kicked even when the queue is empty"
    await asyncio.wait_for(drain, timeout=10)

    assert tr._DRAIN_TASKS == {}, "empty queue must leave no drain task"
    assert await store.list_active("s1") == []


@pytest.mark.asyncio
async def test_single_failure_marks_failed_sends_error_frame_and_continues(env):
    """A failing row is FAILED + one error frame; the drain continues.

    Rows are processed one per turn, so this needs no batching switch: the
    failure of the middle row and the delivery of the row after it are the
    default behaviour under test.
    """
    tr, store, registry, sockets = env.tr, env.store, env.registry, env.sockets
    socket = FakeSocket()
    sockets["s1"] = socket
    ok1 = await _enqueue(store, "s1", "ok-1")
    bad = await _enqueue(store, "s1", "bad")
    ok2 = await _enqueue(store, "s1", "ok-2")
    registry.register("ws", RecordingExecutor(fail_texts={"bad"}))

    await tr.on_turn_finished("s1")

    drain = tr._DRAIN_TASKS.get("s1")
    await asyncio.wait_for(drain, timeout=10)
    assert _status_of(store, ok1.id) == "DELIVERED"
    assert _status_of(store, bad.id) == "FAILED", "failing row must be marked FAILED"
    assert _status_of(store, ok2.id) == "DELIVERED", "drain must continue after a failure"
    errors = [f for f in socket.frames if f.get("event") == "error"]
    assert len(errors) == 1 and "boom: bad" in errors[0].get("content", "")


@pytest.mark.asyncio
async def test_an_exception_marks_the_row_failed_and_the_drain_moves_on(env):
    """Every failing row is finalized on its own; the drain keeps going."""
    tr, store, registry, sockets = env.tr, env.store, env.registry, env.sockets
    socket = FakeSocket()
    sockets["s1"] = socket
    rows = [await _enqueue(store, "s1", text) for text in ("a", "b", "c")]
    attempts: list[str] = []

    class BoomBatchExecutor(iqs.BatchTurnExecutor):
        async def execute_batch(self, session_id, batch, reply_target) -> None:  # noqa: ANN001
            attempts.append(batch[0].message)
            raise RuntimeError("boom-batch")

    registry.register("ws", BoomBatchExecutor())

    await tr.on_turn_finished("s1")

    drain = tr._DRAIN_TASKS.get("s1")
    await asyncio.wait_for(drain, timeout=10)
    assert attempts == ["a", "b", "c"], "each row is its own turn; a failure never stops the drain"
    assert all(_status_of(store, row.id) == "FAILED" for row in rows)
    errors = [f for f in socket.frames if f.get("event") == "error"]
    assert len(errors) == 3 and all("boom-batch" in f.get("content", "") for f in errors)


@pytest.mark.asyncio
async def test_drain_delivers_each_queued_row_in_its_own_turn(env):
    """N queued rows become N turns in FIFO order — one reply per message.

    This is the contract the per-item drain exists for: the old code merged a
    busy session's messages into ONE turn with ONE answer, which read as the
    agent answering a pile of questions at once.
    """
    tr, store, registry = env.tr, env.store, env.registry

    class BatchRecordingExecutor(iqs.BatchTurnExecutor):
        def __init__(self) -> None:
            self.batches: list[list[iqs.TurnInput]] = []

        async def execute_batch(self, session_id, batch, reply_target) -> None:  # noqa: ANN001
            self.batches.append(list(batch))

    rows = [await _enqueue(store, "s1", text) for text in ("a", "b", "c")]
    executor = BatchRecordingExecutor()
    registry.register("ws", executor)

    await tr.on_turn_finished("s1")

    drain = tr._DRAIN_TASKS.get("s1")
    await asyncio.wait_for(drain, timeout=10)
    assert [item.message for batch in executor.batches for item in batch] == ["a", "b", "c"]
    assert all(len(batch) == 1 for batch in executor.batches), (
        "each row must be its own turn, never merged with the next"
    )
    assert [batch[0].claim_row_id for batch in executor.batches] == [row.id for row in rows]
    assert all(batch[0].source == "user" for batch in executor.batches)
    assert all(_status_of(store, row.id) == "DELIVERED" for row in rows)


@pytest.mark.asyncio
async def test_channel_row_without_executor_fails_and_does_not_block_ws_rows(env):
    tr, store, registry = env.tr, env.store, env.registry
    channel_row = await _enqueue(store, "s1", "to-channel", reply_target="channel")
    ws_row = await _enqueue(store, "s1", "to-ws")
    registry.register("ws", RecordingExecutor())

    records: list[Any] = []
    hid = logger.add(records.append, level="WARNING")
    try:
        await tr.on_turn_finished("s1")
        drain = tr._DRAIN_TASKS.get("s1")
        await asyncio.wait_for(drain, timeout=10)
    finally:
        logger.remove(hid)

    assert _status_of(store, channel_row.id) == "FAILED"
    assert _status_of(store, ws_row.id) == "DELIVERED", (
        "missing channel executor must not block ws rows"
    )
    # loguru plain-callable sinks receive the formatted string, not a record dict
    assert any("channel" in rec for rec in records), "a warning must be logged"


@pytest.mark.asyncio
async def test_channel_router_receives_error_frame_on_failure(env):
    tr, store = env.tr, env.store
    sent: list[dict[str, Any]] = []

    class FakeRouter:
        async def send_error(self, session_id: str, content: str) -> None:
            sent.append({"session_id": session_id, "content": content})

    row = await _enqueue(store, "s1", "boom", reply_target="channel")
    env.registry.register("ws", RecordingExecutor())
    tr.register_outbound_router("channel", FakeRouter())

    await tr.on_turn_finished("s1")

    drain = tr._DRAIN_TASKS.get("s1")
    await asyncio.wait_for(drain, timeout=10)
    assert _status_of(store, row.id) == "FAILED", "row has no channel executor → FAILED"
    assert len(sent) == 1 and sent[0]["session_id"] == "s1", (
        "the registered router must receive exactly one error frame"
    )
    assert "No executor registered" in sent[0]["content"], (
        "the error frame must explain the missing executor"
    )


@pytest.mark.asyncio
async def test_drain_survives_claim_failure_and_keeps_processing(env, monkeypatch):
    """A claim DB error must not kill the drain: log, back off, retry."""
    tr, store, registry = env.tr, env.store, env.registry
    r1 = await _enqueue(store, "s1", "first")
    r2 = await _enqueue(store, "s1", "second")
    executor = RecordingExecutor()
    registry.register("ws", executor)

    real_store = store
    claim_failures: list[str] = []

    class FlakyClaimQueue:
        def __getattr__(self, name):
            return getattr(real_store, name)

        async def claim_next(self, session_id: str):
            if not claim_failures:
                claim_failures.append(session_id)
                raise RuntimeError("db hiccup")
            return await real_store.claim_next(session_id)

    monkeypatch.setattr(iqs, "get_default_queue", lambda: FlakyClaimQueue())
    monkeypatch.setattr(tr, "_DRAIN_ERROR_BACKOFF_S", 0.01)

    await tr.on_turn_finished("s1")

    drain = tr._DRAIN_TASKS.get("s1")
    await asyncio.wait_for(drain, timeout=10)
    assert len(claim_failures) == 1, "the claim must fail exactly once"
    assert [call[1] for call in executor.calls] == ["first", "second"], (
        "queued rows must still be processed after the failed claim"
    )
    assert _status_of(store, r1.id) == "DELIVERED"
    assert _status_of(store, r2.id) == "DELIVERED"


# ---------------------------------------------------------------------------
# Single-flight + foreign CLAIMED defer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_flight_concurrent_on_turn_finished_runs_one_drain(env):
    tr, store, registry = env.tr, env.store, env.registry
    row = await _enqueue(store, "s1", "first")
    gate = asyncio.Event()
    executor = RecordingExecutor(gate=gate)
    registry.register("ws", executor)

    await asyncio.gather(tr.on_turn_finished("s1"), tr.on_turn_finished("s1"))

    drain = tr._DRAIN_TASKS.get("s1")
    assert drain is not None and not drain.done(), "a live drain task must exist"
    await tr.on_turn_finished("s1")  # third call while the drain is live
    assert tr._DRAIN_TASKS.get("s1") is drain, "single-flight: drain task must not be replaced"

    gate.set()
    await asyncio.wait_for(drain, timeout=10)
    assert executor.calls == [("s1", "first", "user", None)], "each row must execute exactly once"
    assert _status_of(store, row.id) == "DELIVERED"


@pytest.mark.asyncio
async def test_drain_defers_when_claimed_row_is_foreign_then_picks_up_after(env):
    """A live turn's CLAIMED row defers the drain; its completion picks up."""
    tr, store, registry = env.tr, env.store, env.registry
    r0 = await store.insert_claimed("s1", _payload("live"), "user")  # foreign CLAIMED
    r1 = await _enqueue(store, "s1", "queued")
    executor = RecordingExecutor()
    registry.register("ws", executor)

    await tr.on_turn_finished("s1")  # no claim_row_id → foreign-CLAIMED defer check
    await asyncio.sleep(0.05)
    assert executor.calls == [], "drain must defer while a CLAIMED row is live"
    assert _status_of(store, r1.id) == "QUEUED", "queued row must stay queued"

    await store.mark_terminal(r0.id, "DELIVERED")
    await tr.on_turn_finished("s1")  # the live turn's completion re-triggers
    await _wait_until(
        lambda: _status_of(store, r1.id) == "DELIVERED", what="deferred row picked up"
    )
    assert executor.calls == [("s1", "queued", "user", None)]


# ---------------------------------------------------------------------------
# WsTurnExecutor
# ---------------------------------------------------------------------------


def _fake_generate_multi_factory(
    calls, started=None, *, block=None, on_cancel=None, text_filter=None
):
    """Async-generator fake of async_generate_multi; yields one text chunk + meta.

    Records ``(session_id, [message texts])`` per call so a multi-message batch
    turn is observable. ``started``/``block``/``on_cancel``/``text_filter`` key
    off whether ``text_filter`` is one of the batch's texts.
    """

    async def fake(session_id, messages, is_stream=True, origin=None):
        texts = [getattr(m, "text", str(m)) for m in messages]
        calls.append((session_id, texts))
        matched = text_filter is None or text_filter in texts
        if started is not None and matched:
            started.set()
        if block is not None and matched:
            try:
                await block.wait()
            except asyncio.CancelledError:
                if on_cancel is not None:
                    await on_cancel()
                raise
        yield {"type": "text", "content": f"echo:{'|'.join(texts)}"}
        yield {"type": "meta", "model_name": "fake", "input_tokens": 3, "output_tokens": 5}

    return fake


@pytest.mark.asyncio
async def test_ws_executor_drives_turn_sends_frames_and_marks_delivered(env, monkeypatch):
    tr, store, registry, sockets = env.tr, env.store, env.registry, env.sockets
    socket = FakeSocket()
    sockets["s1"] = socket
    row = await _enqueue(store, "s1", "hello")
    registry.register("ws", tr.WsTurnExecutor())
    calls: list[tuple[str, list[str]]] = []
    # turn_runner resolves async_generate_multi as a module global at call time
    monkeypatch.setattr(tr, "async_generate_multi", _fake_generate_multi_factory(calls))

    await tr.on_turn_finished("s1")

    await _wait_until(
        lambda: _status_of(store, row.id) == "DELIVERED" and len(socket.frames) >= 2,
        what="ws turn driven + frames sent",
    )
    started_frame = next(f for f in socket.frames if f.get("event") == "turn_started")
    assert started_frame["session_id"] == "s1"
    assert started_frame["turn_id"]
    assert started_frame["message_ids"] == []
    chunk = next(f for f in socket.frames if f.get("event") == "chunk")
    assert chunk["content"] == "echo:hello" and chunk["session_id"] == "s1"
    done = next(f for f in socket.frames if f.get("event") == "done")
    assert done["model_name"] == "fake" and done["input_tokens"] == 3
    assert done["message_ids"] == []
    assert env.active_tasks == {}, "driven child task must be unregistered"
    assert calls == [("s1", ["hello"])]


@pytest.mark.asyncio
async def test_ws_executor_adopts_inline_turn_instead_of_double_running(env, monkeypatch):
    """A live inline turn's registered task is adopted, not executed twice."""
    tr, store, registry = env.tr, env.store, env.registry
    row = await _enqueue(store, "s1", "live")
    registry.register("ws", tr.WsTurnExecutor())

    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(tr, "async_generate_multi", _fake_generate_multi_factory(calls))
    gate = asyncio.Event()

    async def inline_task():
        await gate.wait()

    live = asyncio.create_task(inline_task())
    env.active_tasks["s1"] = live

    await tr.on_turn_finished("s1")
    await asyncio.sleep(0.05)
    assert calls == [], "an adopted turn must NOT drive async_generate_multi again"
    assert _status_of(store, row.id) != "DELIVERED", (
        "row is delivered only after the adopted turn finishes"
    )

    gate.set()
    await _wait_until(
        lambda: _status_of(store, row.id) == "DELIVERED", what="adopted turn delivered"
    )
    assert env.active_tasks == {}
    await asyncio.wait_for(live, timeout=5)


@pytest.mark.asyncio
async def test_ws_executor_hitl_sets_pending_flag_and_sends_hitl_request(env, monkeypatch):
    tr, store, registry, sockets = env.tr, env.store, env.registry, env.sockets
    socket = FakeSocket()
    sockets["s1"] = socket
    row = await _enqueue(store, "s1", "with-tool")
    registry.register("ws", tr.WsTurnExecutor())

    monkeypatch.setattr(tr, "async_generate_multi", _fake_generate_multi_factory([]))
    monkeypatch.setattr(tr, "get_pending_interrupt", _interrupt_present)

    await tr.on_turn_finished("s1")

    await _wait_until(
        lambda: _status_of(store, row.id) == "DELIVERED",
        what="hitl turn delivered",
    )
    hitl_frames = [f for f in socket.frames if f.get("event") == "hitl_request"]
    assert len(hitl_frames) == 1
    assert hitl_frames[0]["content"] == {"tool_name": "write_file"}
    assert hitl_frames[0]["message_ids"] == []
    assert env.hitl_sets == [("s1", True)], "hitl_pending must be set when a hitl_request is sent"
    done = next((f for f in socket.frames if f.get("event") == "done"), None)
    assert done is None, "no done frame must follow a hitl_request"


async def _interrupt_present(session_id: str) -> dict[str, Any] | None:
    return {"tool_name": "write_file"}


@pytest.mark.asyncio
async def test_ws_executor_stop_cancels_batch_and_drain_continues_fifo(env, monkeypatch):
    """Stop: the claimed batch is VOIDED (executor), 'stopped' sent, drain continues."""
    tr, store, registry, sockets = env.tr, env.store, env.registry, env.sockets
    socket = FakeSocket()
    sockets["s1"] = socket
    r1 = await _enqueue(store, "s1", "first")
    registry.register("ws", tr.WsTurnExecutor())

    started = asyncio.Event()
    cancelled = asyncio.Event()
    calls: list[tuple[str, list[str]]] = []

    async def on_cancel():
        cancelled.set()

    monkeypatch.setattr(
        tr,
        "async_generate_multi",
        _fake_generate_multi_factory(
            calls, started=started, block=asyncio.Event(), on_cancel=on_cancel, text_filter="first"
        ),
    )

    await tr.on_turn_finished("s1")
    await _wait_until(lambda: "s1" in env.active_tasks, what="child task registered")
    child = env.active_tasks["s1"]
    assert not child.done()
    # A second input arrives while the claimed batch turn runs -> it stays QUEUED.
    r2 = await _enqueue(store, "s1", "second")
    child.cancel()

    await _wait_until(
        lambda: _status_of(store, r1.id) == "VOIDED" and _status_of(store, r2.id) == "DELIVERED",
        what="interrupted row voided + queued row drained",
    )
    assert cancelled.is_set()
    events = [f.get("event") for f in socket.frames]
    assert "stopped" in events, "a stopped frame must be sent to the socket"
    stopped = next(f for f in socket.frames if f.get("event") == "stopped")
    assert stopped["message_ids"] == []
    assert "echo:second" in [f.get("content") for f in socket.frames if f.get("event") == "chunk"]
    assert env.active_tasks == {}, "child task must be unregistered after cancellation"


# ---------------------------------------------------------------------------
# Claim-row resolution regression (AC-4 / AC-7b e2e composition)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws_executor_resolves_own_claimed_row_when_queued_row_predates_dispatch(
    env, monkeypatch
):
    """The executor's claim-row identity must survive an older QUEUED row.

    submit_user_input's idle branch may dispatch a turn while older QUEUED
    rows exist (input queued during hitl_pending, crash-recovery leftovers).
    The executor must attribute its completion to its OWN CLAIMED placeholder;
    the QUEUED row belongs to the subsequent drain.
    """
    tr, store, registry = env.tr, env.store, env.registry
    registry.register("ws", tr.WsTurnExecutor())

    older = await _enqueue(store, "s1", "queued-while-busy")  # QUEUED, created first
    placeholder = await store.insert_claimed("s1", _payload("fresh"), "user")  # newer

    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(tr, "async_generate_multi", _fake_generate_multi_factory(calls))

    await tr.WsTurnExecutor().execute("s1", "fresh", "user", None)

    assert calls == [("s1", ["fresh"])], "the executor drives its own message"
    assert _status_of(store, placeholder.id) == "DELIVERED", (
        "the executor's own CLAIMED placeholder must be marked DELIVERED"
    )
    assert _status_of(store, older.id) == "QUEUED", (
        "the older QUEUED row belongs to the drain — it must not be touched here"
    )


@pytest.mark.asyncio
async def test_cancelling_the_executor_cancels_the_driven_child(env, monkeypatch):
    """Cancelling the EXECUTOR must cancel the driven child and void its row.

    ``await child`` only delivers our cancellation to the executor — without an
    explicit child cancel the turn kept streaming in the background, and the
    CLAIMED row stayed behind (every later drain for the session defers on it).
    """
    tr, store, sockets = env.tr, env.store, env.sockets
    sockets["s1"] = FakeSocket()
    await _enqueue(store, "s1", "long turn")
    row = await store.claim_next("s1")
    assert row is not None

    started = asyncio.Event()
    child_cancelled = asyncio.Event()

    async def _on_cancel():
        child_cancelled.set()

    monkeypatch.setattr(
        tr,
        "async_generate_multi",
        _fake_generate_multi_factory(
            [], started=started, block=asyncio.Event(), on_cancel=_on_cancel
        ),
    )

    batch = [
        tr.TurnInput(
            message="long turn", source="user", message_id=row.client_msg_id, claim_row_id=row.id
        )
    ]
    driving = asyncio.create_task(tr.WsTurnExecutor().execute_batch("s1", batch, None))
    await asyncio.wait_for(started.wait(), timeout=5)

    driving.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await driving

    assert driving.cancelled()
    assert child_cancelled.is_set(), "the driven child must be cancelled with its executor"
    assert _status_of(store, row.id) == "VOIDED", "a cancelled row must never stay CLAIMED"
    assert env.active_tasks == {}, "the child task must be unregistered"
