"""Task 7 integration tests: agent_ws_handler queue-then-drain wiring.

Contract under test (server/trigger/ws/messages.py rewiring + turn_runner):

- generate frame → ``submit_user_input``:
  - idle (STARTED): the dispatched WsTurnExecutor drives the turn — chunk/done
    frames stream to the socket and NO "queued" frame is sent. The handler
    itself must NOT drive an inline turn (no double streaming).
  - busy: exact queued frame ``{"event": "queued", "session_id", "position",
    "queue_size", "message_id"}``; no turn starts; row stays QUEUED.
  - queue full: exact error frame; no new row.
  - duplicate msg_id: silent — no frames, no new row.
- stop frame: cancels ONLY the current turn (its row VOIDED via marker), sends
  "stopped", then the drain continues FIFO with the queued row.
- hitl_response frame: clears hitl_pending, drives resume_agent, and the drain
  picks up rows queued during the HITL wait afterwards.
- hitl interrupt: hitl_request frame + REAL session_state.set_hitl_pending.
"""

import asyncio
import json
import sqlite3
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from robyn import WebSocketAdapter, WebSocketDisconnect

import server.service.stream.turn_runner as turn_runner
from agent.tools.subagent.registry import session_state
from server.queue.user_input_queue import (
    MAX_ACTIVE_PER_SESSION,
    UserInputQueue,
    UserInputQueueStatus,
)
from server.service.stream import input_queue as iqs

pytestmark = pytest.mark.unit


def _wsm():
    from server.trigger.ws import messages as wsm  # noqa: PLC0415

    return wsm


class _HandlerSocket:
    """WS double for driving agent_ws_handler directly.

    receive_text parks on a waiter until the next push (the handler must not
    see a spurious disconnect mid-test); close() surfaces a real
    WebSocketDisconnect so the handler exits. send_text is a real coroutine
    (T8 lesson) that records decoded frames.
    """

    def __init__(self, ws_id: str = "test-ws-id") -> None:
        # Production Robyn assigns unique websocket ids; the default exists for
        # older tests. Tests driving MULTIPLE sockets concurrently must pass
        # distinct ws_id values or register/unregister will collide on id.
        self.id = ws_id  # messages.py logs websocket.id at handler entry
        # The agent socket requires the gateway token on the handshake (the
        # handler closes token-less connections).
        from server.trigger import auth

        self.query_params = {"token": auth.gateway_token()}
        self.frames: list[dict[str, Any]] = []
        self._inbound: deque[str] = deque()
        self._waiter: asyncio.Future | None = None
        self._closed = False

    def push(self, frame: dict[str, Any]) -> None:
        self._inbound.append(json.dumps(frame))
        if self._waiter is not None and not self._waiter.done():
            self._waiter.set_result(None)
            self._waiter = None

    def close(self) -> None:
        self._closed = True
        if self._waiter is not None and not self._waiter.done():
            self._waiter.set_exception(WebSocketDisconnect())
            self._waiter = None

    async def receive_text(self) -> str:
        if not self._inbound:
            if self._closed:
                raise WebSocketDisconnect()
            self._waiter = asyncio.get_running_loop().create_future()
            try:
                await self._waiter
            finally:
                self._waiter = None
        return self._inbound.popleft()

    async def send_text(self, raw: str) -> None:
        self.frames.append(json.loads(raw))


@asynccontextmanager
async def _handler_session(socket: _HandlerSocket):
    task = asyncio.ensure_future(_wsm().agent_ws_handler(cast(WebSocketAdapter, socket)))
    await asyncio.sleep(0.05)
    try:
        yield task
    finally:
        socket.close()
        try:
            await asyncio.wait_for(task, timeout=10)
        except asyncio.CancelledError:  # noqa: S110
            pass


def _msg_frame(
    session_id: str, msg_id: str, text: str, *, origin: str | None = None
) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "session_id": session_id,
        "msg_id": msg_id,
        "multi_modal_message": {"text": text},
    }
    if origin is not None:
        frame["origin"] = origin
    return frame


def _payload(text: str) -> str:
    return json.dumps({"text": text, "image_base64_list": []}, ensure_ascii=False)


async def _enqueue(store: UserInputQueue, session_id: str, text: str, **kwargs):
    row, _position = await store.enqueue(session_id, _payload(text), "user", **kwargs)
    return row


def _status_of(store: UserInputQueue, row_id: str) -> str | None:
    conn = sqlite3.connect(store._db_path)  # noqa: SLF001
    try:
        cur = conn.execute("SELECT status FROM user_input_queue WHERE id = ?", (row_id,))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _events(socket: _HandlerSocket) -> list[str]:
    events: list[str] = []
    for frame in socket.frames:
        event = frame.get("event")
        assert isinstance(event, str), "every WS frame carries an event name"
        events.append(event)
    return events


async def _wait_until(pred, timeout: float = 5.0, what: str = "condition") -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pred():
        if loop.time() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        await asyncio.sleep(0.02)


async def _no_interrupt(session_id: str) -> dict[str, Any] | None:
    return None


def _simple_generate_factory(calls, *, on_text=None, origins=None):
    async def fake(session_id, messages, is_stream=True, origin=None):
        texts = [getattr(m, "text", str(m)) for m in messages]
        calls.append((session_id, texts))
        if origins is not None:
            origins.append(origin)
        if on_text is not None:
            await on_text(texts)
        yield {"type": "text", "content": f"echo:{'|'.join(texts)}"}
        yield {"type": "meta", "model_name": "fake", "input_tokens": 3, "output_tokens": 5}

    return fake


def _resume_generate_factory(calls):
    async def fake(session_id, decision, hitl_message, edited_args):
        calls.append((session_id, decision, hitl_message))
        yield {"type": "text", "content": "echo:resume"}
        yield {"type": "meta", "model_name": "fake", "input_tokens": 7, "output_tokens": 9}

    return fake


@pytest.fixture
def ws_env(monkeypatch, tmp_path: Path):
    store = UserInputQueue(db_path=tmp_path / "subagent_registry.db")
    wsm = _wsm()
    detector = {"busy": False}
    inline_calls: list[tuple[str, str]] = []
    drain_calls: list[tuple[str, str]] = []
    drain_origins: list[dict[str, object] | None] = []
    socket_holder: dict[str, _HandlerSocket] = {}

    def fake_detect(session_key: str):
        return SimpleNamespace(
            session_id=session_key,
            busy=detector["busy"],
            reason="busy" if detector["busy"] else "idle",
        )

    monkeypatch.setattr(iqs, "get_default_queue", lambda: store)
    monkeypatch.setattr(iqs, "detect_state", fake_detect)
    # The generate path must go through the queue executor; an inline
    # async_generate call would be the double-turn regression this guards.
    # raising=False: async_generate is no longer a direct call site in wsm
    # (moved to turn_runner); the patch stays as a regression tripwire — if
    # anything starts calling it inline from the wsm namespace again, the
    # fake increments inline_calls and these tests fail.
    monkeypatch.setattr(
        wsm, "async_generate", _simple_generate_factory(inline_calls), raising=False
    )
    monkeypatch.setattr(
        turn_runner,
        "async_generate_multi",
        _simple_generate_factory(drain_calls, origins=drain_origins),
    )
    monkeypatch.setattr(wsm, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(turn_runner, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(
        turn_runner, "get_websocket_by_session_id", lambda session_id: socket_holder.get("socket")
    )
    import runtime.session.ws_push as ws_push

    # The fixture pins the reply socket when a test sets one; otherwise the
    # REAL registry must answer (the handler-registration test relies on the
    # socket the handler itself registered).
    _real_bag = ws_push.relation_register.get_websockets_by_session_id

    monkeypatch.setattr(
        ws_push.relation_register,
        "get_websockets_by_session_id",
        lambda sid: [socket_holder["socket"]] if socket_holder.get("socket") else _real_bag(sid),
    )

    return SimpleNamespace(
        store=store,
        wsm=wsm,
        detector=detector,
        inline_calls=inline_calls,
        drain_calls=drain_calls,
        drain_origins=drain_origins,
        socket_holder=socket_holder,
    )


@pytest.fixture(autouse=True)
def _hermetic_state():
    wsm = _wsm()
    wsm._active_tasks.clear()
    turn_runner._DRAIN_TASKS.clear()
    iqs._SESSION_LOCKS.clear()
    session_state._HITL_PENDING.clear()
    yield
    for task in list(turn_runner._DRAIN_TASKS.values()):
        task.cancel()
    for task in list(wsm._active_tasks.values()):
        task.cancel()
    wsm._active_tasks.clear()
    turn_runner._DRAIN_TASKS.clear()
    iqs._SESSION_LOCKS.clear()
    session_state._HITL_PENDING.clear()


# ---------------------------------------------------------------------------
# Generate frame → submit_user_input
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idle_message_starts_turn_and_completes_without_queued_frame(ws_env):
    wsm, drain_calls, inline_calls = (
        ws_env.wsm,
        ws_env.drain_calls,
        ws_env.inline_calls,
    )
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "hello"))
        await _wait_until(
            lambda: any(f.get("event") == "done" for f in socket.frames),
            what="done frame for idle message",
        )
        await _wait_until(lambda: turn_runner._DRAIN_TASKS == {}, what="drain exited")
        assert "queued" not in _events(socket), "STARTED must not send a queued frame"
        assert inline_calls == [], "handler must NOT drive an inline async_generate turn"
        assert drain_calls == [("s1", ["hello"])], "the executor drives the turn exactly once"
        assert ws_env.drain_origins == [{"origin": "user"}], "a WS user turn is stamped origin=user"
        assert _events(socket)[-1] == "done"
        # The unregistration happens in the executor's on_finish (after the
        # `done` frame), so wait for it instead of racing the task's last step.
        await _wait_until(
            lambda: wsm._active_tasks == {},
            what="executor task unregistered after completion",
        )


@pytest.mark.asyncio
async def test_client_origin_marker_is_accepted_and_user_origin_applied(ws_env):
    """A client origin='user' marker is validated; the entry stamps user origin."""
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "hello", origin="user"))
        await _wait_until(
            lambda: any(f.get("event") == "done" for f in socket.frames),
            what="done frame for marked message",
        )
        await _wait_until(lambda: turn_runner._DRAIN_TASKS == {}, what="drain exited")
        assert ws_env.drain_calls == [("s1", ["hello"])]
        assert ws_env.drain_origins == [{"origin": "user"}]


@pytest.mark.asyncio
async def test_unsupported_client_origin_is_ignored_and_still_user(ws_env):
    """A client cannot self-declare an internal origin; it is ignored."""
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "hello", origin="task_intent"))
        await _wait_until(
            lambda: any(f.get("event") == "done" for f in socket.frames),
            what="done frame for unsupported origin",
        )
        await _wait_until(lambda: turn_runner._DRAIN_TASKS == {}, what="drain exited")
        assert ws_env.drain_calls == [("s1", ["hello"])]
        assert ws_env.drain_origins == [{"origin": "user"}]


@pytest.mark.asyncio
async def test_busy_message_gets_exact_queued_frame_and_no_turn(ws_env):
    store, drain_calls = ws_env.store, ws_env.drain_calls
    ws_env.detector["busy"] = True
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "while-busy"))
        await _wait_until(lambda: socket.frames, what="queued frame")
        assert socket.frames == [
            {
                "event": "queued",
                "session_id": "s1",
                "position": 1,
                "queue_size": 1,
                "message_id": "m1",
            }
        ], "queued frame payload must match the Task 7 contract exactly"
        assert drain_calls == [], "a busy session must not start a turn"
        assert ws_env.wsm._active_tasks == {}
        row = (await store.list_active("s1"))[0]
        assert row.status is UserInputQueueStatus.QUEUED


@pytest.mark.asyncio
async def test_queue_full_returns_error_frame(ws_env):
    store = ws_env.store
    ws_env.detector["busy"] = True
    for i in range(MAX_ACTIVE_PER_SESSION):
        await _enqueue(store, "s1", f"pre-{i}")
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m-overflow", "one too many"))
        await _wait_until(lambda: socket.frames, what="queue-full error frame")
        assert socket.frames == [
            {
                "event": "error",
                "session_id": "s1",
                "content": "Input queue full; please try again later",
            }
        ], "QUEUE_FULL must produce the exact error frame"
        assert await store.count_active("s1") == MAX_ACTIVE_PER_SESSION, "no row must be added"


@pytest.mark.asyncio
async def test_duplicate_msg_id_is_silent(ws_env):
    store = ws_env.store
    ws_env.detector["busy"] = True
    await _enqueue(store, "s1", "original", client_msg_id="m1")
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "duplicate"))
        await asyncio.sleep(0.1)
        assert socket.frames == [], "DEDUPED must be silent"
        assert await store.count_active("s1") == 1


@pytest.mark.asyncio
async def test_a_late_replay_after_delivery_is_also_silent(ws_env):
    """The reconnect replay may arrive after the original turn finished.

    The ACTIVE dedup alone would miss that terminal row; the frame must still
    be silent and must not create a second row / turn.
    """
    store = ws_env.store
    ws_env.detector["busy"] = True
    row = await _enqueue(store, "s1", "original", client_msg_id="m-late")
    await store.mark_terminal(row.id, UserInputQueueStatus.DELIVERED)
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m-late", "original"))
        await asyncio.sleep(0.1)
        assert socket.frames == [], "a replay of a DELIVERED message must be silent"
        assert await store.count_active("s1") == 0
        # No new row: the delivered row is the only one.
        conn = sqlite3.connect(store._db_path)  # noqa: SLF001
        try:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM user_input_queue WHERE session_id = 's1'"
                ).fetchone()[0]
                == 1
            )
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Queue management frames: cancel_queued / edit_queued / send_now
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_queued_frame_voids_the_row_and_acks(ws_env):
    store = ws_env.store
    ws_env.detector["busy"] = True
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "queued"))
        await _wait_until(lambda: socket.frames, what="queued frame")
        row = (await store.list_active("s1"))[0]

        socket.push({"type": "cancel_queued", "session_id": "s1", "msg_id": "m1"})
        await _wait_until(
            lambda: any(f.get("event") == "queued_cancelled" for f in socket.frames),
            what="queued_cancelled ack",
        )
        assert socket.frames[-1] == {
            "event": "queued_cancelled",
            "session_id": "s1",
            "msg_id": "m1",
            "ok": True,
        }
        assert _status_of(store, row.id) == "VOIDED"
        assert await store.count_active("s1") == 0
        assert ws_env.drain_calls == [], "a cancelled queued message never runs"


@pytest.mark.asyncio
async def test_cancel_queued_unknown_msg_id_acks_not_ok(ws_env):
    """The ack carries ok=False for a msg_id that is not a live QUEUED row."""
    ws_env.detector["busy"] = True
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push({"type": "cancel_queued", "session_id": "s1", "msg_id": "ghost"})
        await _wait_until(lambda: socket.frames, what="queued_cancelled ack")
        assert socket.frames == [
            {
                "event": "queued_cancelled",
                "session_id": "s1",
                "msg_id": "ghost",
                "ok": False,
            }
        ]


@pytest.mark.asyncio
async def test_edit_queued_frame_rewrites_the_payload_and_acks(ws_env):
    store = ws_env.store
    ws_env.detector["busy"] = True
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "before"))
        await _wait_until(lambda: socket.frames, what="queued frame")
        row = (await store.list_active("s1"))[0]

        socket.push({"type": "edit_queued", "session_id": "s1", "msg_id": "m1", "message": "after"})
        await _wait_until(
            lambda: any(f.get("event") == "queued_updated" for f in socket.frames),
            what="queued_updated ack",
        )
        assert socket.frames[-1] == {
            "event": "queued_updated",
            "session_id": "s1",
            "msg_id": "m1",
            "ok": True,
        }
        rows = await store.list_active("s1")
        assert [r.id for r in rows] == [row.id], "same row, no re-enqueue"
        assert json.loads(rows[0].payload)["text"] == "after"


@pytest.mark.asyncio
async def test_send_now_prioritizes_before_cancelling_the_running_turn(ws_env):
    """The drain kicked off by the cancel must claim the prioritised row FIRST."""
    store, drain_calls = ws_env.store, ws_env.drain_calls
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    block = asyncio.Event()
    started = asyncio.Event()

    async def block_first(texts: list[str]):
        if "first" not in texts:
            return
        started.set()
        try:
            await block.wait()
        except asyncio.CancelledError:
            for row in await store.list_active("s1"):
                if row.status is UserInputQueueStatus.CLAIMED:
                    await store.mark_terminal(row.id, "VOIDED")  # marker stand-in
            raise

    turn_runner.async_generate_multi = _simple_generate_factory(drain_calls, on_text=block_first)

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "first"))
        await _wait_until(lambda: started.is_set(), what="first turn running")
        ws_env.detector["busy"] = True
        socket.push(_msg_frame("s1", "m2", "second"))
        socket.push(_msg_frame("s1", "m3", "third"))
        await _wait_until(
            lambda: len([f for f in socket.frames if f.get("event") == "queued"]) == 2,
            what="two queued frames",
        )

        socket.push({"type": "send_now", "session_id": "s1", "msg_id": "m3"})
        await _wait_until(
            lambda: drain_calls.count(("s1", ["third"])) == 1,
            what="third delivered",
        )
        await _wait_until(
            lambda: ("s1", ["second"]) in drain_calls and turn_runner._DRAIN_TASKS == {},
            what="second delivered and drain finished",
        )

    assert [texts for _sid, texts in drain_calls] == [["first"], ["third"], ["second"]], (
        "send_now must re-order the queue before the cancel-triggered drain claims"
    )
    acks = [f for f in socket.frames if f.get("event") == "send_now_ack"]
    assert acks == [{"event": "send_now_ack", "session_id": "s1", "msg_id": "m3", "ok": True}]
    contents = [f.get("content") for f in socket.frames if f.get("event") == "chunk"]
    assert contents.index("echo:third") < contents.index("echo:second")
    assert await store.count_active("s1") == 0, "all rows terminal after the drain"


@pytest.mark.asyncio
async def test_send_now_unknown_msg_id_does_not_cancel_the_running_turn(ws_env):
    """A refused send_now must leave the running turn alone."""
    wsm = ws_env.wsm
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    block = asyncio.Event()
    started = asyncio.Event()

    async def block_first(texts: list[str]):
        if "first" not in texts:
            return
        started.set()
        await block.wait()

    turn_runner.async_generate_multi = _simple_generate_factory(
        ws_env.drain_calls, on_text=block_first
    )

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "first"))
        await _wait_until(lambda: started.is_set(), what="turn running")

        socket.push({"type": "send_now", "session_id": "s1", "msg_id": "ghost"})
        await _wait_until(
            lambda: any(f.get("event") == "send_now_ack" for f in socket.frames),
            what="send_now_ack",
        )
        assert socket.frames[-1] == {
            "event": "send_now_ack",
            "session_id": "s1",
            "msg_id": "ghost",
            "ok": False,
        }
        assert "s1" in wsm._active_tasks, "the running turn must not be cancelled"
        assert not wsm._active_tasks["s1"].done()

        block.set()


# ---------------------------------------------------------------------------
# Stop: cancel current turn only, drain continues FIFO
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_cancels_current_turn_and_drain_continues_fifo(ws_env):
    store, wsm, drain_calls = ws_env.store, ws_env.wsm, ws_env.drain_calls
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    started = asyncio.Event()
    cancelled = asyncio.Event()
    block = asyncio.Event()

    async def block_and_void(texts: list[str]):
        if "first" not in texts:
            return
        started.set()
        try:
            await block.wait()
        except asyncio.CancelledError:
            for row in await store.list_active("s1"):
                if row.status is UserInputQueueStatus.CLAIMED:
                    await store.mark_terminal(row.id, "VOIDED")  # T6 marker stand-in
            cancelled.set()
            raise

    wsm.async_generate = _simple_generate_factory(ws_env.inline_calls)  # unused here
    turn_runner.async_generate_multi = _simple_generate_factory(drain_calls, on_text=block_and_void)

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "first"))
        await _wait_until(lambda: "s1" in wsm._active_tasks, what="executor task registered")
        ws_env.detector["busy"] = True
        socket.push(_msg_frame("s1", "m2", "second"))
        await _wait_until(
            lambda: any(f.get("event") == "queued" for f in socket.frames),
            what="queued frame for m2",
        )
        # The submit behind m2 inserted the queued row — track THAT row
        # (a manual _enqueue here would create a second row the drain must
        # also finish before list_active runs dry).
        r2 = next(
            row
            for row in await store.list_active("s1")
            if row.status is UserInputQueueStatus.QUEUED
        )

        socket.push({"type": "stop", "session_id": "s1"})
        await _wait_until(
            lambda: _status_of(store, r2.id) == "DELIVERED" and cancelled.is_set(),
            what="interrupted turn voided + queued turn drained",
        )

    r1 = (await store.list_active("s1")) + []
    assert r1 == [], "both rows must be terminal after the drain"
    events = _events(socket)
    assert "stopped" in events, "stop must surface a stopped frame"
    assert events.count("stopped") >= 1
    assert "echo:second" in [f.get("content") for f in socket.frames if f.get("event") == "chunk"]
    assert events[-1] == "done", "the drained turn finishes with a done frame"
    assert wsm._active_tasks == {}
    await _wait_until(lambda: turn_runner._DRAIN_TASKS == {}, what="drain task self-cleanup")


@pytest.mark.asyncio
async def test_stop_with_no_active_turn_only_acks(ws_env):
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push({"type": "stop", "session_id": "s1"})
        await _wait_until(lambda: socket.frames, what="stop ack")
        assert socket.frames == [
            {
                "event": "stopped",
                "session_id": "s1",
                "content": "",
                # Additive: no breakpoint exists for this session.
                "resumable": False,
                "message_ids": [],
            }
        ]
        assert ws_env.wsm._active_tasks == {}


# ---------------------------------------------------------------------------
# Resume (hitl_response) + hitl interrupt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resume_clears_hitl_pending_and_drains_queued_after(ws_env, monkeypatch):
    store, wsm = ws_env.store, ws_env.wsm
    session_state.set_hitl_pending("s1", True)
    r1 = await _enqueue(store, "s1", "queued-during-hitl")  # queued during the HITL wait
    resume_calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(wsm, "resume_agent", _resume_generate_factory(resume_calls))

    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(
            {"type": "hitl_response", "session_id": "s1", "decision": "approve", "message": ""}
        )
        await _wait_until(
            lambda: _status_of(store, r1.id) == "DELIVERED",
            what="resume completed and queued row drained",
        )
        await _wait_until(lambda: turn_runner._DRAIN_TASKS == {}, what="drain exited")

    assert session_state._is_hitl_pending("s1") is False, "resume must clear hitl_pending"
    assert resume_calls == [("s1", "approve", "")]
    contents = [f.get("content") for f in socket.frames if f.get("event") == "chunk"]
    assert "echo:resume" in contents
    assert "echo:queued-during-hitl" in contents, "the drain must execute the HITL-wait row"
    assert _events(socket).count("done") == 2, "resume done + drained-turn done"


@pytest.mark.asyncio
async def test_hitl_interrupt_sets_hitl_pending(ws_env, monkeypatch):
    store = ws_env.store

    async def interrupt_present(session_id: str):
        return {"tool_name": "write_file"}

    monkeypatch.setattr(turn_runner, "get_pending_interrupt", interrupt_present)
    socket = _HandlerSocket()
    ws_env.socket_holder["socket"] = socket

    async with _handler_session(socket):
        socket.push(_msg_frame("s1", "m1", "needs-approval"))
        await _wait_until(
            lambda: any(f.get("event") == "hitl_request" for f in socket.frames),
            what="hitl_request frame",
        )

    frame = socket.frames[-1]
    assert frame["event"] == "hitl_request"
    assert frame["session_id"] == "s1"
    assert frame["content"] == {"tool_name": "write_file"}
    assert frame["message_ids"] == ["m1"]
    # The turn identity is generated by the queue executor; only presence is stable.
    assert isinstance(frame["turn_id"], str) and frame["turn_id"]
    assert session_state._is_hitl_pending("s1") is True, "hitl_pending must be set for real"
    rows = await store.list_active("s1")
    # The row can still be CLAIMED right after the frame arrives — wait for
    # the terminal transition instead of asserting it racefully.
    await _wait_until(
        lambda: all(_status_of(store, r.id) == "DELIVERED" for r in rows),
        what="hitl turn's row delivered",
    )
    assert await store.list_active("s1") == [], "the hitl turn's row must be terminal (DELIVERED)"
    assert "done" not in _events(socket), "no done frame may follow a hitl_request"


# ---------------------------------------------------------------------------
# Socket registration (relation_register) — streaming frame routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generation_streams_via_relation_register_registration(ws_env, monkeypatch):
    """The handler must register the agent WS socket in relation_register.

    Regression (2026-09-06): the Task 7 executor resolves the reply socket via
    relation_register.get_websocket_by_session_id, but the handler never
    registered the per-message agent WS — every executor frame went to
    _send_ws(None, ...) and was silently dropped, so the client never saw any
    streaming output. This test runs the REAL registry lookup end to end.
    """
    from runtime.session.relation_register import relation_register

    monkeypatch.setattr(
        turn_runner,
        "get_websocket_by_session_id",
        relation_register.get_websocket_by_session_id,
    )
    saved = (
        dict(relation_register.websocket_id_to_session_id),
        dict(relation_register.session_id_to_websocket_id),
        dict(relation_register.websocket_id_to_ws),
    )
    try:
        socket = _HandlerSocket()
        async with _handler_session(socket):
            socket.push(_msg_frame("s1", "m1", "hello"))
            await _wait_until(
                lambda: any(f.get("event") == "done" for f in socket.frames),
                what="done frame streamed through relation_register lookup",
            )
            assert relation_register.get_websocket_by_session_id("s1") is socket, (
                "the live handler socket must be registered under the session"
            )
            assert any(
                f.get("event") == "chunk" and f.get("content") == "echo:hello"
                for f in socket.frames
            ), "chunk frames must reach the registered socket"
        assert relation_register.get_websocket_by_session_id("s1") is None, (
            "handler exit must unregister the socket"
        )
    finally:
        relation_register.websocket_id_to_session_id.clear()
        relation_register.session_id_to_websocket_id.clear()
        relation_register.websocket_id_to_ws.clear()
        relation_register.websocket_id_to_session_id.update(saved[0])
        relation_register.session_id_to_websocket_id.update(saved[1])
        relation_register.websocket_id_to_ws.update(saved[2])


@pytest.mark.asyncio
async def test_stop_frame_does_not_hijack_session_binding(ws_env, monkeypatch):
    """Only generation frames may register the socket.

    The client sends ``stop`` on a separate connection that never reads stream
    frames; if a stop frame registered that socket, a concurrently streaming
    turn would have its frames routed into a dead end.
    """
    from runtime.session.relation_register import relation_register

    # Stream the first turn through the REAL registry lookup (ws_env patches
    # this seam to an empty holder, which would starve socket_a of frames).
    monkeypatch.setattr(
        turn_runner,
        "get_websocket_by_session_id",
        relation_register.get_websocket_by_session_id,
    )

    saved = (
        dict(relation_register.websocket_id_to_session_id),
        dict(relation_register.session_id_to_websocket_id),
        dict(relation_register.websocket_id_to_ws),
    )
    try:
        socket_a = _HandlerSocket(ws_id="ws-a")
        async with _handler_session(socket_a):
            socket_a.push(_msg_frame("s1", "m1", "hello"))
            await _wait_until(
                lambda: any(f.get("event") == "done" for f in socket_a.frames),
                what="first turn done",
            )
            assert relation_register.get_websocket_by_session_id("s1") is socket_a, (
                "the generation socket must be registered under the session"
            )

            socket_b = _HandlerSocket(ws_id="ws-b")
            async with _handler_session(socket_b):
                socket_b.push({"type": "stop", "session_id": "s1"})
                await _wait_until(
                    lambda: any(f.get("event") == "stopped" for f in socket_b.frames),
                    what="stop ack on the separate socket",
                )
                assert relation_register.get_websocket_by_session_id("s1") is socket_a, (
                    "a stop frame on a separate socket must not hijack the binding"
                )
            assert relation_register.get_websocket_by_session_id("s1") is socket_a, (
                "the stop socket's disconnect must not clear the generation socket's binding"
            )
        assert relation_register.get_websocket_by_session_id("s1") is None, (
            "handler exit must unregister the socket"
        )
    finally:
        relation_register.websocket_id_to_session_id.clear()
        relation_register.session_id_to_websocket_id.clear()
        relation_register.websocket_id_to_ws.clear()
        relation_register.websocket_id_to_session_id.update(saved[0])
        relation_register.session_id_to_websocket_id.update(saved[1])
        relation_register.websocket_id_to_ws.update(saved[2])


@pytest.mark.asyncio
async def test_handler_catchall_failure_sends_error_frame(ws_env, monkeypatch):
    """Failures inside the receive loop's catch-all must reach the client.

    The per-message socket sends one generate frame and then waits for stream
    frames; an exception swallowed with only a log line (e.g. submit_user_input
    or MultiModalMessage construction raising) would leave the socket hanging
    forever with neither a done nor an error terminal state.
    """
    from runtime.session.relation_register import relation_register

    saved = (
        dict(relation_register.websocket_id_to_session_id),
        dict(relation_register.session_id_to_websocket_id),
        dict(relation_register.websocket_id_to_ws),
    )
    try:
        socket = _HandlerSocket(ws_id="ws-err")

        async def boom(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("queue store unavailable")

        monkeypatch.setattr(iqs, "submit_user_input", boom)

        async with _handler_session(socket):
            socket.push(_msg_frame("s1", "m1", "hello"))
            await _wait_until(
                lambda: any(f.get("event") == "error" for f in socket.frames),
                what="error frame on submit_user_input failure",
            )
        err = next(f for f in socket.frames if f.get("event") == "error")
        assert err["session_id"] == "s1"
        assert "queue store unavailable" in err["content"]
        assert "queued" not in _events(socket), "failed submit must not fake a queued ack"
    finally:
        relation_register.websocket_id_to_session_id.clear()
        relation_register.session_id_to_websocket_id.clear()
        relation_register.websocket_id_to_ws.clear()
        relation_register.websocket_id_to_session_id.update(saved[0])
        relation_register.session_id_to_websocket_id.update(saved[1])
        relation_register.websocket_id_to_ws.update(saved[2])
