"""Unit tests for server/service/lifecycle/auto_turn.py (Task 8: idle auto-turn trigger)."""

import asyncio
import json

import pytest
from langchain_core.messages import HumanMessage

pytestmark = pytest.mark.unit


def _mod():
    from server.service.lifecycle import auto_turn

    return auto_turn


def _sq():
    from agent.tools.subagent.announce import steering_queue

    return steering_queue


def _injection(run_id="run-1"):
    return HumanMessage(
        content="[subagent:run-1] child finished: done",
        metadata={
            "internal": True,
            "provenance": "subagent_completion",
            "run_id": run_id,
            "status": "completed",
        },
    )


def _fake_generate(calls, started, block, finished):
    # origin kwarg (Task 4 subagent-origin-tagging): _drive_turn now forwards
    # the injection's carrier metadata as origin; recorded as calls[i][2].
    async def fake(session_id, multi_modal_message, is_stream=True, origin=None):
        calls.append((session_id, multi_modal_message.text, origin))
        started.set()
        if block is not None:
            try:
                await asyncio.wait_for(block.wait(), timeout=10)
            except asyncio.CancelledError:
                raise
        yield {"type": "text", "content": "hello"}
        yield {"type": "meta", "model_name": "fake", "input_tokens": 3, "output_tokens": 5}
        finished.set()

    return fake


def _fake_detect(monkeypatch, at, state):
    from agent.tools.subagent.registry.session_state import SessionState

    def fake(session_key):
        return SessionState(session_id=session_key, busy=state["busy"], reason=state["reason"])

    monkeypatch.setattr(at, "detect_state", fake)


class _FakeWebSocket:
    def __init__(self):
        self.sent = []

    def send_text(self, payload):
        self.sent.append(payload)


async def _no_interrupt(session_id):
    return None


@pytest.fixture(autouse=True)
def _clean_state():
    at = _mod()
    sq = _sq()
    saved = dict(sq._QUEUE_HOLDER)
    at._INFLIGHT.clear()
    sq._QUEUE_HOLDER.clear()
    yield
    for task in list(at._INFLIGHT.values()):
        task.cancel()
    at._INFLIGHT.clear()
    sq._QUEUE_HOLDER.clear()
    sq._QUEUE_HOLDER.update(saved)


async def _cancel_inflight(at):
    tasks = [t for t in at._INFLIGHT.values() if not t.done()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _wait_started(started):
    for _ in range(200):
        if started.is_set():
            return
        await asyncio.sleep(0.01)
    assert started.is_set(), "fake generate never started"


@pytest.mark.asyncio
async def test_idle_triggers_new_turn(monkeypatch):
    at = _mod()
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    monkeypatch.setattr(at, "enqueue_steering", _spy := _make_spy())
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(
        at, "async_generate", _fake_generate(calls, started, asyncio.Event(), finished)
    )

    result = await at.maybe_trigger_auto_turn("sess-1", _injection())

    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    assert result.session_key == "sess-1"
    await _wait_started(started)
    assert len(calls) == 1 and calls[0][0] == "sess-1" and calls[0][1].startswith("[subagent:")
    assert not finished.is_set()  # fire-and-forget: caller returned before turn finished
    assert not _spy.calls
    await _cancel_inflight(at)


def _make_spy():
    class _Spy:
        def __init__(self):
            self.calls = []

        async def __call__(self, session_key, message):
            self.calls.append((session_key, message))
            return None

    return _Spy()


@pytest.mark.asyncio
async def test_double_trigger_idempotent(monkeypatch):
    at = _mod()
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    spy = _make_spy()
    monkeypatch.setattr(at, "enqueue_steering", spy)
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(
        at, "async_generate", _fake_generate(calls, started, asyncio.Event(), finished)
    )

    r1 = await at.maybe_trigger_auto_turn("sess-1", _injection())
    r2 = await at.maybe_trigger_auto_turn("sess-1", _injection())

    assert r1.outcome == at.AutoTurnOutcome.TRIGGERED
    assert r2.outcome == at.AutoTurnOutcome.ALREADY_PENDING
    await _wait_started(started)
    await asyncio.sleep(0.05)
    assert len(calls) == 1  # fake generate started exactly once
    assert not spy.calls
    inflight = at._INFLIGHT.get("sess-1")
    assert inflight is not None and not inflight.done()
    await _cancel_inflight(at)


@pytest.mark.asyncio
async def test_busy_not_triggered(monkeypatch):
    """A session somebody else owns refuses the trigger outright.

    ``ws_task``/``answering`` are NOT in this set any more: they are the
    ending turn's own drain (the caller is that turn's graph hook), so they
    defer instead — pinned by the two tests below.
    """
    at = _mod()
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(at, "async_generate", _fake_generate(calls, started, None, finished))
    spy = _make_spy()
    monkeypatch.setattr(at, "enqueue_steering", spy)
    for reason in ("hitl_pending", "auto_turn_inflight"):
        _fake_detect(monkeypatch, at, {"busy": True, "reason": reason})
        result = await at.maybe_trigger_auto_turn("sess-1", _injection())
        assert result.outcome == at.AutoTurnOutcome.BUSY
        assert result.reason == reason
    assert not at._INFLIGHT
    assert not calls and not spy.calls


@pytest.mark.asyncio
async def test_self_busy_defers_until_the_turn_finishes(monkeypatch):
    """ws_task/answering defer, then fire once the ending turn released them.

    This is the plan-continuation path: the enforcer's after_agent hook runs
    while the client's stream task is still live, so an immediate trigger used
    to see "busy" and silently drop the directive (the gate "did not work").
    """
    at = _mod()
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(at, "async_generate", _fake_generate(calls, started, None, finished))
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setitem(at.TODOLIST_INFRA, "continuation_self_idle_poll_s", 0.01)

    state = {"busy": True, "reason": "ws_task"}
    _fake_detect(monkeypatch, at, state)

    result = await at.maybe_trigger_auto_turn("sess-defer", _injection("run-d1"))
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    # Hold the task handle: the runner pops itself from _INFLIGHT when it ends.
    task = at._INFLIGHT["sess-defer"]

    # The stream is still draining: no model call yet.
    await asyncio.sleep(0.05)
    assert calls == []

    # The turn ends → the deferred runner fires the real turn. Wait generously:
    # a loaded batch can take seconds to schedule the runner.
    state.update(busy=False, reason="idle")
    for _ in range(1000):
        if started.is_set():
            break
        await asyncio.sleep(0.01)
    assert started.is_set(), "the deferred runner never fired after the turn ended"
    await asyncio.wait_for(task, timeout=20)
    assert calls and calls[0][0] == "sess-defer"
    assert finished.is_set()


@pytest.mark.asyncio
async def test_self_busy_that_never_clears_is_dropped(monkeypatch):
    """A user turn taking over inside the cap cancels the continuation."""
    at = _mod()
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(at, "async_generate", _fake_generate(calls, started, None, finished))
    spy = _make_spy()
    monkeypatch.setattr(at, "enqueue_steering", spy)
    _fake_detect(monkeypatch, at, {"busy": True, "reason": "ws_task"})

    # Shrink the cap and the poll so the drop happens fast.
    monkeypatch.setitem(at.TODOLIST_INFRA, "continuation_self_idle_wait_s", 0.05)
    monkeypatch.setitem(at.TODOLIST_INFRA, "continuation_self_idle_poll_s", 0.01)

    result = await at.maybe_trigger_auto_turn("sess-takeover", _injection("run-t1"))
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    task = at._INFLIGHT["sess-takeover"]  # the runner pops itself when it ends
    await asyncio.wait_for(task, timeout=20)

    assert calls == []  # never injected into somebody else's turn
    assert not spy.calls  # and nothing silently persisted
    assert at._INFLIGHT.get("sess-takeover") is None


@pytest.mark.asyncio
async def test_self_busy_wakes_immediately_on_idle_notification(monkeypatch):
    """M8: a busy-signal notification wakes the deferred runner at once.

    The fallback poll is set to 5 s, so a start inside ~1 s can only come from
    the event. The wake is a HINT: the runner re-runs ``detect_state`` before
    firing (the same check the old poll made).
    """
    at = _mod()
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(at, "async_generate", _fake_generate(calls, started, None, finished))
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setitem(at.TODOLIST_INFRA, "continuation_self_idle_poll_s", 5.0)

    state = {"busy": True, "reason": "ws_task"}
    _fake_detect(monkeypatch, at, state)

    result = await at.maybe_trigger_auto_turn("sess-event", _injection("run-ev"))
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    task = at._INFLIGHT["sess-event"]
    await asyncio.sleep(0.05)
    assert calls == []  # the ending stream is still draining

    # When the ending turn releases its busy signals and publishes the change
    from agent.tools.subagent.registry import session_state

    state.update(busy=False, reason="idle")
    session_state.notify_busy_signals_changed("sess-event")

    # Then the deferred runner fires before the 5 s fallback could.
    await asyncio.wait_for(started.wait(), timeout=4.0)
    await asyncio.wait_for(task, timeout=10)
    assert calls and calls[0][0] == "sess-event"
    assert finished.is_set()


@pytest.mark.asyncio
async def test_idle_notification_for_another_session_does_not_wake(monkeypatch):
    """The notification is keyed: an unrelated session's change cannot wake this wait."""
    at = _mod()
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(at, "async_generate", _fake_generate(calls, started, None, finished))
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setitem(at.TODOLIST_INFRA, "continuation_self_idle_poll_s", 0.5)
    monkeypatch.setitem(at.TODOLIST_INFRA, "continuation_self_idle_wait_s", 30.0)

    state = {"busy": True, "reason": "ws_task"}
    _fake_detect(monkeypatch, at, state)

    result = await at.maybe_trigger_auto_turn("sess-keyed", _injection("run-k"))
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    try:
        await asyncio.sleep(0.05)
        from agent.tools.subagent.registry import session_state

        session_state.notify_busy_signals_changed("some-other-session")
        await asyncio.sleep(0.1)
        assert calls == []  # still waiting for ITS OWN session
    finally:
        await _cancel_inflight(at)


@pytest.mark.asyncio
async def test_user_input_no_longer_cancels_turn(monkeypatch, tmp_path):
    """Task 8 new queueing semantics: user input mid-turn queues; the auto
    turn is NOT cancelled, completes normally, and no PENDING requeue happens."""
    from agent.tools.subagent.announce.steering_queue import SteeringQueue
    from agent.tools.subagent.registry.pending_injections import PendingInjectionStore

    at = _mod()
    sq = _sq()
    store = PendingInjectionStore(db_path=tmp_path / "t.db")
    sq._QUEUE_HOLDER["queue"] = SteeringQueue(store=store)  # real seam, tmp DB
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    ws = _FakeWebSocket()
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: ws)
    import runtime.session.ws_push as ws_push

    monkeypatch.setattr(ws_push.relation_register, "get_websockets_by_session_id", lambda sid: [ws])
    block = asyncio.Event()
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(at, "async_generate", _fake_generate(calls, started, block, finished))
    injection = _injection("run-u1")

    result = await at.maybe_trigger_auto_turn("sess-u", injection)
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    await _wait_started(started)
    _fake_detect(
        monkeypatch, at, {"busy": True, "reason": "ws_task"}
    )  # user frame arrived mid-turn
    block.set()  # user input queues; the auto turn runs to completion
    await asyncio.wait_for(at._INFLIGHT["sess-u"], timeout=10)

    events = [json.loads(p).get("event") for p in ws.sent]
    assert events[-1] == "done"  # turn completed, not cancelled
    assert "stopped" not in events
    assert finished.is_set()
    item = await store.get("run-u1")
    assert item is None  # no PENDING requeue under the new queueing semantics
    assert at._INFLIGHT.get("sess-u") is None


@pytest.mark.asyncio
async def test_unknown_session_returns_busy():
    at = _mod()
    result = await at.maybe_trigger_auto_turn("   ", _injection())
    assert result.outcome == at.AutoTurnOutcome.BUSY
    assert result.reason == "unknown_session"
    assert not at._INFLIGHT


@pytest.mark.asyncio
async def test_normal_turn_sends_chunk_and_done(monkeypatch):
    at = _mod()
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    ws = _FakeWebSocket()
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: ws)
    import runtime.session.ws_push as ws_push

    monkeypatch.setattr(ws_push.relation_register, "get_websockets_by_session_id", lambda sid: [ws])
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(at, "async_generate", _fake_generate(calls, started, None, finished))

    result = await at.maybe_trigger_auto_turn("sess-2", _injection())
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    await asyncio.wait_for(at._INFLIGHT["sess-2"], timeout=10)

    frames = [json.loads(p) for p in ws.sent]
    assert frames[0] == {
        "event": "chunk",
        "session_id": "sess-2",
        "type": "text",
        "content": "hello",
    }
    assert frames[-1]["event"] == "done" and frames[-1]["model_name"] == "fake"
    assert finished.is_set() and "sess-2" not in at._INFLIGHT


@pytest.mark.asyncio
async def test_cancelled_runner_joins_consumer_unwind(monkeypatch):
    """F3 regression: a cancelled runner must JOIN its consumer's unwind.

    Pre-fix, the runner's cancel handler cancelled the consumer but returned
    without waiting for it: the consumer's finally (on_turn_finished, queue
    I/O) was left to be cut by event-loop teardown, poisoning the
    UserInputQueue singleton for every later event loop (order-dependent 10 s
    stall in this very file). The runner task may only complete once the
    consumer is fully unwound.
    """
    at = _mod()
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    monkeypatch.setattr(at, "enqueue_steering", _make_spy())
    calls, started, finished = [], asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(
        at, "async_generate", _fake_generate(calls, started, asyncio.Event(), finished)
    )

    unwound = asyncio.Event()

    async def slow_on_turn_finished(session_id, claim_row_id=None):
        # Stand-in for the real queue I/O: long enough that a runner which
        # orphaned its consumer is long gone before this completes.
        await asyncio.sleep(0.2)
        unwound.set()

    monkeypatch.setattr(at, "on_turn_finished", slow_on_turn_finished)

    result = await at.maybe_trigger_auto_turn("sess-join", _injection())
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    await _wait_started(started)
    runner = at._INFLIGHT["sess-join"]
    runner.cancel()
    await asyncio.gather(runner, return_exceptions=True)

    assert unwound.is_set(), (
        "runner finished while its consumer was still unwinding "
        "(on_turn_finished never completed) - queue singleton poisoning window"
    )


# ===========================================================================
# The continuation gate wired to the REAL trigger: turn end -> directive
# delivery -> the consecutive-continuation ceiling (agent e2e seam)
# ===========================================================================


@pytest.mark.integration
class TestContinuationGateEndToEnd:
    """The whole chain runs for real: the enforcer's turn-end hook, the
    production ``maybe_trigger_auto_turn`` registration, and what the model
    would actually receive (the injection text handed to generate)."""

    SID = "sess-cap-e2e"

    @pytest.fixture()
    def gate(self, monkeypatch):
        from agent.middlewares.todo_continuation import core as tc
        from agent.tools.taskflow.registry import store_sqlite as flow_store
        from agent.tools.todolist import stagnation_tracker as st
        from agent.tools.todolist.registry import store_sqlite as todo_store

        monkeypatch.setattr(
            todo_store,
            "get_todos_sync",
            lambda session_id: [
                {
                    "content": "finish the report",
                    "status": "pending",
                    "priority": "high",
                    "flow_id": None,
                    "step_id": None,
                }
            ],
        )
        monkeypatch.setattr(flow_store, "get_active_flows_sync", lambda session_id: [])
        st.reset(self.SID)
        yield tc, st
        st.reset(self.SID)

    @pytest.mark.asyncio
    async def test_the_gate_delivers_through_the_real_trigger_and_caps(self, monkeypatch, gate):
        at = _mod()
        tc, st = gate
        from runtime import hooks

        # The production wiring: the enforcer resolves this hook and calls it.
        hooks.register(hooks.MAYBE_TRIGGER_AUTO_TURN, at.maybe_trigger_auto_turn)
        try:
            _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
            monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
            monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
            monkeypatch.setattr(at, "enqueue_steering", _make_spy())
            calls, started, finished = [], asyncio.Event(), asyncio.Event()
            monkeypatch.setattr(
                at, "async_generate", _fake_generate(calls, started, None, finished)
            )

            async def _drive(state: dict) -> None:
                """Run one turn end and wait for the auto turn it armed.

                The runner pops itself from ``_INFLIGHT`` when it finishes, so
                the handle is taken before the first yield after the enforcer
                returned (``maybe_trigger_auto_turn`` has zero awaits: the task
                exists and has not started yet at that instant).
                """
                await tc.PlanContinuationEnforcer().aafter_agent(state)
                runner = at._INFLIGHT.get(self.SID)
                if runner is not None:
                    await asyncio.wait_for(runner, timeout=10)

            # Turn 1 — a real user turn ends with the plan still open.
            await _drive({"session_id": self.SID})

            assert len(calls) == 1 and calls[0][0] == self.SID
            assert "[SYSTEM DIRECTIVE: TODO CONTINUATION]" in calls[0][1]
            assert st.continuation_turns(self.SID) == 1
            assert st.is_stopped(self.SID) is False

            # The ceiling: the NEXT continuation turn spends the last turn.
            monkeypatch.setattr(st, "continuation_cap", lambda: 1)
            cont_state = {
                "session_id": self.SID,
                "messages": [
                    HumanMessage(
                        content=calls[0][1],
                        metadata={"origin": "todo_continuation", "internal": True},
                    )
                ],
            }
            await _drive(cont_state)

            assert len(calls) == 2
            assert "[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]" in calls[1][1]
            assert "(1/1 continuation turns)" in calls[1][1]
            assert st.is_stopped(self.SID) is True

            # Latched: the gate stays silent at the next turn end ...
            await _drive(cont_state)
            assert len(calls) == 2

            # ... until a real user message resets the budget and the latch.
            # (The user read the summary for two minutes: the pending cooldown
            # from the previous injection has expired by the time they answer.)
            st._last_inject_time[self.SID] = st._now() - 120.0
            await _drive({"session_id": self.SID})

            assert len(calls) == 3
            assert "[SYSTEM DIRECTIVE: TODO CONTINUATION]" in calls[2][1]
            assert st.is_stopped(self.SID) is False
        finally:
            hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)


@pytest.mark.asyncio
async def test_a_continuation_fired_inside_an_auto_turn_chains(monkeypatch):
    """An auto turn's own after_agent continuation must not refuse itself.

    Regression (2026-12-14): `_INFLIGHT[session]` is the running auto-turn task,
    so the continuation hook it fires saw ALREADY_PENDING and the plan chain
    stopped after the first auto turn (13 todos left, turn reported done).
    """
    at = _mod()
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    monkeypatch.setattr(at, "enqueue_steering", _make_spy())
    calls: list[str] = []
    results: list[object] = []

    async def fake_generate(session_id, multi_modal_message, is_stream=True, origin=None):
        calls.append(multi_modal_message.text)
        if len(calls) == 1:
            results.append(await at.maybe_trigger_auto_turn(session_id, _injection("run-2")))
        yield {"type": "text", "content": "work"}
        yield {"type": "meta", "model_name": "fake", "input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(at, "async_generate", fake_generate)

    first = await at.maybe_trigger_auto_turn("sess-chain", _injection("run-1"))
    assert first.outcome == at.AutoTurnOutcome.TRIGGERED
    for _ in range(300):
        if len(calls) >= 2:
            break
        await asyncio.sleep(0.01)

    assert len(calls) == 2, calls
    assert results and getattr(results[0], "outcome") == at.AutoTurnOutcome.TRIGGERED
    await _cancel_inflight(at)


@pytest.mark.asyncio
async def test_auto_turn_holds_main_lane_during_turn(monkeypatch):
    """LANE P0-1: auto-turn must occupy one MAIN slot for its whole turn.

    Without the wrapper, auto-turn escapes the global cap that queued user
    turns obey and can burst under a subagent-completion storm.
    """
    from runtime.lane import LaneType, get_lane_manager

    at = _mod()
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    monkeypatch.setattr(at, "enqueue_steering", _make_spy())
    lane = get_lane_manager().get_lane(LaneType.MAIN)
    before = lane.active_count

    block = asyncio.Event()
    started = asyncio.Event()
    monkeypatch.setattr(
        at,
        "async_generate",
        _fake_generate([], started, block, asyncio.Event()),
    )
    result = await at.maybe_trigger_auto_turn("sess-lane", _injection("run-lane"))
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    await _wait_started(started)
    assert lane.active_count == before + 1  # slot held while the turn runs

    block.set()
    # Wait for the consumer to finish and release the slot.
    for _ in range(300):
        if lane.active_count == before:
            break
        await asyncio.sleep(0.01)
    assert lane.active_count == before


@pytest.mark.asyncio
async def test_auto_turn_main_lane_refusal_abandons_injection(monkeypatch):
    """LANE P0-1: a MAIN-lane refusal must return the injection, not drop it."""
    from runtime.lane import LaneType

    at = _mod()
    _fake_detect(monkeypatch, at, {"busy": False, "reason": "idle"})
    monkeypatch.setattr(at, "get_pending_interrupt", _no_interrupt)
    monkeypatch.setattr(at, "get_websocket_by_session_id", lambda sid: None)
    spy = _make_spy()
    monkeypatch.setattr(at, "enqueue_steering", spy)
    called = []

    async def _refusing_slot(lane_type):
        called.append(lane_type)
        raise RuntimeError(f"Lane {lane_type} acquire refused: gateway is draining")
        yield  # pragma: no cover - makes this an async context manager

    import contextlib

    # _drive_turn does a local `from runtime.lane import lane_slot`, so patching
    # the module attribute is what its call resolves.
    monkeypatch.setattr(
        "runtime.lane.lane_slot",
        lambda lt: contextlib.asynccontextmanager(_refusing_slot)(lt),
    )

    result = await at.maybe_trigger_auto_turn("sess-refuse", _injection("run-refuse"))
    assert result.outcome == at.AutoTurnOutcome.TRIGGERED
    for _ in range(300):
        if spy.calls:
            break
        await asyncio.sleep(0.01)
    assert called and called[0] == LaneType.MAIN
    assert len(spy.calls) == 1  # injection abandoned exactly once
