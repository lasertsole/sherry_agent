"""Unit tests for the plan-continuation enforcer middleware (todos + TaskFlow flows).

Uses the installed langchain 1.3.9 hook contract: ``aafter_agent(state, runtime)``
returning ``None`` (the continuation prompt is delivered through the
fire-and-forget ``maybe_trigger_auto_turn`` path, never a state update).

Hermetic: ``store_sqlite.get_todos_sync`` is monkeypatched and the
``maybe_trigger_auto_turn`` runtime hook is replaced by a spy (or deliberately
left unregistered to prove the no-op degradation); every injected prompt is
asserted to arrive as a ``HumanMessage`` whose text carries the design-doc
marker. No real sleeps, no DB writes.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any, as_state


from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.messages import HumanMessage

import agent.middlewares.todo_continuation.core as tc
from agent.tools.todolist import stagnation_tracker as st
from agent.tools.todolist.registry import store_sqlite as todo_store
from runtime import hooks

pytestmark = [pytest.mark.unit]

_SID = "sess-tc"
_CONTINUATION_MARKER = "[SYSTEM DIRECTIVE: TODO CONTINUATION]"
_WAIT_ONLY_MARKER = "[SYSTEM DIRECTIVE: STEPS IN FLIGHT]"
_RECOVERY_MARKER = "[SYSTEM DIRECTIVE: RECOVERY MODE]"


def _todo(
    content: str,
    status: str,
    *,
    priority: str = "high",
    flow_id: str | None = None,
    step_id: str | None = None,
) -> dict:
    return {
        "content": content,
        "status": status,
        "priority": priority,
        "flow_id": flow_id,
        "step_id": step_id,
    }


def _state(session_id: str = _SID, error: BaseException | None = None) -> dict:
    state: dict[str, Any] = {"session_id": session_id}
    if error is not None:
        state["error"] = error
    return state


def _patch_todos(monkeypatch: pytest.MonkeyPatch, todos: list[dict]) -> None:
    monkeypatch.setattr(todo_store, "get_todos_sync", lambda session_id: list(todos))


def _step(step_id: str, status: str, task: str = "", deps: list[str] | None = None) -> dict:
    return {
        "step_id": step_id,
        "task": task or f"task-{step_id}",
        "depends_on": list(deps or []),
        "status": status,
    }


def _flow(steps: list[dict], *, flow_id: str = "flow-1", status: str = "running") -> dict:
    return {
        "flow_id": flow_id,
        "status": status,
        "state": {"description": f"{flow_id} work", "steps": list(steps)},
    }


def _patch_flows(monkeypatch: pytest.MonkeyPatch, flows: list[dict]) -> None:
    """Seed the TaskFlow half of the plan (``_active_flows`` reads this lazily)."""
    from agent.tools.taskflow.registry import store_sqlite as flow_store

    monkeypatch.setattr(flow_store, "get_active_flows_sync", lambda session_id: list(flows))


@pytest.fixture(autouse=True)
def _no_flows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Todo-only by default: every existing case keeps its exact behaviour."""
    _patch_flows(monkeypatch, [])


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    st.reset(_SID)
    yield
    st.reset(_SID)


@pytest.fixture()
def spy_auto_turn() -> Iterator[list[tuple[str, HumanMessage]]]:
    """Capture ``maybe_trigger_auto_turn(session_key, injection)`` hook calls."""
    calls: list[tuple[str, HumanMessage]] = []

    async def _spy(session_key: str, injection: HumanMessage) -> object:
        calls.append((session_key, injection))
        return object()

    hooks.register(hooks.MAYBE_TRIGGER_AUTO_TURN, _spy)
    yield calls
    hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)


# ============================================================================
# (a) No todos -> reset + no injection
# ============================================================================


@pytest.mark.asyncio
async def test_no_todos_resets_and_does_not_inject(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [])
    st._stagnation_count[_SID] = 2
    st._last_snapshot[_SID] = "stale"

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert result is None
    assert spy_auto_turn == []
    assert _SID not in st._stagnation_count


# ============================================================================
# (b) Incomplete -> continuation prompt injected once + mark_injected recorded
# ============================================================================


@pytest.mark.asyncio
async def test_incomplete_injects_continuation_once(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(
        monkeypatch,
        [
            _todo("build api", "pending"),
            _todo("write tests", "in_progress", flow_id="f1", step_id="s2"),
            _todo("ship it", "completed"),
        ],
    )

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert result is None
    assert len(spy_auto_turn) == 1
    session_key, injection = spy_auto_turn[0]
    assert session_key == f"agent:main:session:{_SID}"
    assert isinstance(injection, HumanMessage)
    assert _CONTINUATION_MARKER in injection.content
    assert "build api" in injection.content
    assert "write tests" in injection.content
    # Status block reports the remaining count and flow/step association.
    assert "2 remaining" in injection.content
    assert "flow f1 / s2" in injection.content
    # Injector provenance: the chat shows these directives as a neutral system
    # card, never as a message the user sent.
    assert as_any(injection).metadata.get("origin") == "todo_continuation"
    # mark_injected recorded -> the session is now inside the cooldown window.
    assert st.is_in_cooldown(_SID) is True


# ============================================================================
# (c) Cooldown suppresses the second injection
# ============================================================================


@pytest.mark.asyncio
async def test_cooldown_suppresses_second_injection(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [_todo("build api", "pending")])
    middleware = tc.PlanContinuationEnforcer()

    await middleware.aafter_agent(as_any(as_state(_state))())
    await middleware.aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1


# ============================================================================
# (d) Stagnation -> recovery prompt, attempts capped
# ============================================================================


@pytest.mark.asyncio
async def test_stagnation_triggers_recovery_prompt_capped(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [_todo("build api", "pending")])
    middleware = tc.PlanContinuationEnforcer()

    for _ in range(12):
        await middleware.aafter_agent(as_any(as_state(_state))())

    recoveries = [c for c in spy_auto_turn if _RECOVERY_MARKER in c[1].content]
    continuations = [c for c in spy_auto_turn if _CONTINUATION_MARKER in c[1].content]

    assert len(continuations) == 1
    assert len(recoveries) == st._MAX_RECOVERY_ATTEMPTS
    assert st._recovery_attempts[_SID] == st._MAX_RECOVERY_ATTEMPTS
    # Recovery prompts still carry the design-doc status block.
    assert "build api" in recoveries[0][1].content


# ============================================================================
# (e) Abort error -> no injection
# ============================================================================


@pytest.mark.asyncio
async def test_abort_error_skips_injection(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [_todo("build api", "pending")])

    result = await tc.PlanContinuationEnforcer().aafter_agent(
        as_any(as_state(_state))(error=RuntimeError("operation cancelled"))
    )

    assert result is None
    assert spy_auto_turn == []


@pytest.mark.asyncio
async def test_non_abort_error_still_injects(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [_todo("build api", "pending")])

    result = await tc.PlanContinuationEnforcer().aafter_agent(
        as_any(as_state(_state))(error=RuntimeError("invalid JSON from model"))
    )

    assert result is None
    assert len(spy_auto_turn) == 1


# ============================================================================
# (f) All done -> reset + no injection
# ============================================================================


@pytest.mark.asyncio
async def test_a_reminded_plan_resets_and_does_not_inject_again(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    rows = [_todo("a", "completed"), _todo("b", "cancelled")]
    _patch_todos(monkeypatch, rows)
    tc._reminded_plans[_SID] = tc._plan_fingerprint(rows, [])
    st._stagnation_count[_SID] = 2

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert result is None
    assert spy_auto_turn == []
    assert _SID not in st._stagnation_count


@pytest.mark.asyncio
async def test_all_done_forks_the_skill_review(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """The completion hook is the extraction's ONLY entry point.

    It hangs off this branch on purpose: the plan is complete exactly here, and
    the trigger keeps its own gates (fingerprint, in-flight lock, nudge option),
    so a plan that was already extracted forks nothing.
    """
    import agent.middlewares.summarization.background_reviews as review_mod

    forked: list[str] = []

    async def _record(session_id: str) -> None:
        forked.append(session_id)

    monkeypatch.setattr(review_mod, "maybe_trigger_skill_review", _record)
    rows = [_todo("a", "completed"), _todo("b", "completed")]
    _patch_todos(monkeypatch, rows)
    tc._reminded_plans[_SID] = tc._plan_fingerprint(rows, [])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert forked == [_SID]
    assert spy_auto_turn == [], "a finished plan must not arm a continuation turn"


@pytest.mark.asyncio
async def test_an_incomplete_plan_never_forks_the_extraction(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    import agent.middlewares.summarization.background_reviews as review_mod

    forked: list[str] = []
    monkeypatch.setattr(
        review_mod, "maybe_trigger_skill_review", lambda session_id: forked.append(session_id)
    )
    _patch_todos(monkeypatch, [_todo("a", "completed"), _todo("b", "pending")])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert forked == []


# ============================================================================
# (g) auto_turn raising -> swallowed (fail-open)
# ============================================================================


@pytest.mark.asyncio
async def test_auto_turn_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_todos(monkeypatch, [_todo("build api", "pending")])

    async def _boom(session_key: str, injection: HumanMessage) -> object:
        raise RuntimeError("auto turn exploded")

    hooks.register(hooks.MAYBE_TRIGGER_AUTO_TURN, _boom)
    try:
        result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())
    finally:
        hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)

    assert result is None
    # Fail-open: a failed injection must not mark the session as injected, so
    # the next turn retries instead of being locked out by a phantom cooldown.
    assert _SID not in st._last_inject_time


@pytest.mark.asyncio
async def test_missing_hook_degrades_to_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    """No server assembled: the trigger hook resolves to None -> silent no-op."""
    _patch_todos(monkeypatch, [_todo("build api", "pending")])
    hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert result is None
    # Nothing injected -> not marked injected -> the next turn retries.
    assert _SID not in st._last_inject_time


# ============================================================================
# (h) Blank session -> no-op
# ============================================================================


@pytest.mark.asyncio
async def test_blank_session_is_noop(monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list) -> None:
    _patch_todos(monkeypatch, [_todo("build api", "pending")])

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_state({"session_id": "   "}))

    assert result is None
    assert spy_auto_turn == []


@pytest.mark.asyncio
async def test_non_dict_state_is_noop(spy_auto_turn: list) -> None:
    result = await tc.PlanContinuationEnforcer().aafter_agent(as_state(None))
    assert result is None
    assert spy_auto_turn == []


# ============================================================================
# (f) The TaskFlow half of the plan: an open board gates the turn too
# ============================================================================


@pytest.mark.asyncio
async def test_open_flow_without_todos_still_gates_the_turn(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """The reported gap: a plan that lives only on the board was never gated."""
    _patch_todos(monkeypatch, [])
    _patch_flows(
        monkeypatch,
        [
            _flow(
                [
                    _step("step-1", "done"),
                    _step("step-2", "dispatched"),
                    _step("step-3", "blocked", deps=["step-2"]),
                ]
            )
        ],
    )

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert result is None
    assert len(spy_auto_turn) == 1
    content = spy_auto_turn[0][1].content
    # A dispatched step is in flight → the wait-only directive, not "go do more".
    assert _WAIT_ONLY_MARKER in content
    assert _CONTINUATION_MARKER not in content
    assert "TaskFlow board (open flows)" in content
    assert "flow-1 [running]" in content
    assert "1/3 steps done" in content
    assert "step step-1 (done): task-step-1" in content
    assert "step step-2 (dispatched): task-step-2" in content
    # The board's next actions are spelled out, not left to guesswork.
    assert "taskflow(action='wait_all')" in content
    assert "taskflow(action='finish')" in content


@pytest.mark.asyncio
async def test_a_settled_but_open_flow_asks_for_closure(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """Every step green is NOT completion: the flow itself has to be closed."""
    _patch_todos(monkeypatch, [])
    _patch_flows(monkeypatch, [_flow([_step("step-1", "done"), _step("step-2", "done")])])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    content = spy_auto_turn[0][1].content
    assert "still open" in content
    assert "taskflow(action='finish')" in content


@pytest.mark.asyncio
async def test_a_finished_plan_never_nudges(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """No todos and no non-terminal flow: the gate stays silent (and resets)."""
    _patch_todos(monkeypatch, [])
    _patch_flows(monkeypatch, [])
    st._stagnation_count[_SID] = 3
    st._last_snapshot[_SID] = "stale"

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert result is None
    assert spy_auto_turn == []
    assert _SID not in st._stagnation_count


@pytest.mark.asyncio
async def test_todos_and_flows_share_one_directive(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [_todo("write the design doc", "pending")])
    _patch_flows(monkeypatch, [_flow([_step("step-1", "ready")])])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    content = spy_auto_turn[0][1].content
    # One directive carries both surfaces: the todo list AND the board.
    assert "write the design doc" in content
    assert "flow-1 [running]" in content
    assert "step step-1 (ready): task-step-1" in content
    assert "1 remaining" in content


@pytest.mark.asyncio
async def test_a_long_flow_is_clipped_in_the_directive(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [])
    steps = [_step(f"step-{i}", "ready") for i in range(1, 26)]
    _patch_flows(monkeypatch, [_flow(steps)])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    content = spy_auto_turn[0][1].content
    assert "step step-20 (ready): task-step-20" in content
    assert "step step-21 (ready)" not in content
    assert "+5 more steps" in content


@pytest.mark.asyncio
async def test_a_broken_taskflow_read_degrades_to_the_todo_half(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """A store error must not break the turn — the gate keeps its todo half."""
    _patch_todos(monkeypatch, [_todo("build api", "pending")])
    from agent.tools.taskflow.registry import store_sqlite as flow_store

    def _boom(session_id: str) -> list[dict]:
        raise RuntimeError("taskflow db is gone")

    monkeypatch.setattr(flow_store, "get_active_flows_sync", _boom)

    result = await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert result is None
    assert len(spy_auto_turn) == 1
    content = spy_auto_turn[0][1].content
    assert "build api" in content
    assert "TaskFlow board" not in content


_BLOCKED_ONLY_MARKER = "[SYSTEM DIRECTIVE: TASKFLOW BLOCKED]"


@pytest.mark.asyncio
async def test_a_blocked_only_flow_asks_for_a_decision_not_more_work(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """Every remaining step blocked: "continue working" cannot advance it."""
    _patch_todos(monkeypatch, [])
    blocked = _step("step-2", "blocked", deps=["step-1"])
    blocked["block_reason"] = "StepJudge blocked: no evidence"
    cascade = _step("step-3", "blocked", deps=["step-2"])
    _patch_flows(monkeypatch, [_flow([_step("step-1", "done"), blocked, cascade])])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    content = spy_auto_turn[0][1].content
    assert _BLOCKED_ONLY_MARKER in content
    assert _CONTINUATION_MARKER not in content
    assert "do NOT mark it done" in content
    assert "taskflow(action='replan'" in content
    assert "taskflow(action='cancel'" in content
    assert "step step-2 (blocked): task-step-2" in content


@pytest.mark.asyncio
async def test_a_pending_todo_keeps_the_normal_continuation(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """A todo the model CAN advance means the plan is not blocked-only."""
    _patch_todos(monkeypatch, [_todo("write the docs", "pending")])
    _patch_flows(monkeypatch, [_flow([_step("step-1", "blocked")])])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    content = spy_auto_turn[0][1].content
    assert _CONTINUATION_MARKER in content
    assert _BLOCKED_ONLY_MARKER not in content


@pytest.mark.asyncio
async def test_a_ready_sibling_uses_the_wait_only_directive(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """A ready step is in flight too: wait + process, do not declare completion.

    A ready sibling alongside a blocked step used to keep the normal
    continuation (the flow "could still move by itself"). The B-class wait-only
    rule widens in-flight to dispatched/ready: while any child can still produce
    a result, the only safe instruction is to wait for it first.
    """
    _patch_todos(monkeypatch, [])
    _patch_flows(
        monkeypatch,
        [_flow([_step("step-1", "blocked"), _step("step-2", "ready")])],
    )

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    content = spy_auto_turn[0][1].content
    assert _WAIT_ONLY_MARKER in content
    assert _CONTINUATION_MARKER not in content
    assert _BLOCKED_ONLY_MARKER not in content
    assert "taskflow(action='wait_all')" in content
    assert "Do NOT declare completion" in content
    # The old directive's framing must be absent — that is the whole fix.
    assert "Continue working on the next pending task" not in content


@pytest.mark.asyncio
async def test_in_flight_step_outweighs_a_pending_todo(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """Even with advanceable todos, a running child forces the wait-only frame."""
    _patch_todos(monkeypatch, [_todo("write the docs", "pending")])
    _patch_flows(monkeypatch, [_flow([_step("step-1", "dispatched")])])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    content = spy_auto_turn[0][1].content
    assert _WAIT_ONLY_MARKER in content
    assert _CONTINUATION_MARKER not in content
    # The todo surface is still visible — the directive gains a scope limit,
    # it does not hide the rest of the plan.
    assert "write the docs" in content


@pytest.mark.asyncio
async def test_a_settled_but_open_flow_keeps_the_normal_continuation(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """Closing a settled flow is actionable even when another flow is blocked."""
    _patch_todos(monkeypatch, [])
    _patch_flows(
        monkeypatch,
        [
            _flow([_step("step-1", "blocked")]),
            _flow([_step("other-1", "done")], flow_id="flow-2"),
        ],
    )

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    content = spy_auto_turn[0][1].content
    assert _CONTINUATION_MARKER in content
    assert _BLOCKED_ONLY_MARKER not in content
    assert "taskflow(action='finish')" in content


# ===========================================================================
# todo-usage accounting + the tracking nudge (plan: todo_reminder)
# ===========================================================================


class TestTodowriteAccounting:
    def test_turns_advance_and_todowrite_resets(self):
        st.reset("s-usage")
        for _ in range(3):
            st.record_turn("s-usage")
        assert st.turns_since_todowrite("s-usage") == 3

        st.record_todowrite("s-usage")

        assert st.turns_since_todowrite("s-usage") == 0

    def test_reset_clears_the_counter(self):
        st.record_turn("s-usage-reset")
        st.reset("s-usage-reset")

        assert st.turns_since_todowrite("s-usage-reset") == 0

    def test_a_turn_is_detected_by_its_todowrite_tool_call(self):
        from langchain_core.messages import AIMessage

        assert tc._turn_used_todowrite({"messages": [AIMessage(content="")]}) is False
        assert (
            tc._turn_used_todowrite(
                {
                    "messages": [
                        AIMessage(
                            content="",
                            tool_calls=[{"name": "todo", "args": {}, "id": "c1"}],
                        )
                    ]
                }
            )
            is True
        )

    @pytest.mark.asyncio
    async def test_the_nudge_is_appended_once_the_threshold_is_crossed(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """10 turns without todo → the continuation directive gains the review_mod."""
        sid = "s-nudge"
        _patch_todos(monkeypatch, [_todo("pending work", "pending")])
        st.reset(sid)
        # 9 prior turns + the turn ending now = the 10th turn without todo.
        for _ in range(9):
            st.record_turn(sid)

        injected: list[str] = []

        async def _capture(_self, _session_id: str, prompt: str) -> None:
            injected.append(prompt)

        monkeypatch.setattr(tc.PlanContinuationEnforcer, "_inject", _capture)

        await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))(sid))

        assert injected, "the continuation directive must fire"
        assert "[REMINDER: TODO TRACKING]" in injected[0]
        assert "10 turns" in injected[0]

    @pytest.mark.asyncio
    async def test_no_nudge_below_the_threshold(self, monkeypatch: pytest.MonkeyPatch):
        sid = "s-nudge-low"
        _patch_todos(monkeypatch, [_todo("pending work", "pending")])
        st.reset(sid)
        for _ in range(3):
            st.record_turn(sid)

        injected: list[str] = []

        async def _capture(_self, _session_id: str, prompt: str) -> None:
            injected.append(prompt)

        monkeypatch.setattr(tc.PlanContinuationEnforcer, "_inject", _capture)

        await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))(sid))

        assert injected and "[REMINDER: TODO TRACKING]" not in injected[0]

    @pytest.mark.asyncio
    async def test_a_todowrite_this_turn_resets_the_counter(self, monkeypatch: pytest.MonkeyPatch):
        from langchain_core.messages import AIMessage

        sid = "s-nudge-reset"
        _patch_todos(monkeypatch, [_todo("pending work", "pending")])
        st.reset(sid)
        for _ in range(10):
            st.record_turn(sid)

        injected: list[str] = []

        async def _capture(_self, _session_id: str, prompt: str) -> None:
            injected.append(prompt)

        monkeypatch.setattr(tc.PlanContinuationEnforcer, "_inject", _capture)
        state = _state(sid)
        state["messages"] = [
            AIMessage(content="", tool_calls=[{"name": "todo", "args": {}, "id": "c1"}])
        ]

        await tc.PlanContinuationEnforcer().aafter_agent(as_state(state))

        assert st.turns_since_todowrite(sid) == 0
        assert injected and "[REMINDER: TODO TRACKING]" not in injected[0]

    @pytest.mark.asyncio
    async def test_recovery_mode_carries_no_nudge(self, monkeypatch: pytest.MonkeyPatch):
        """Recovery already tells the model to run todo — no stacking."""
        sid = "s-nudge-recovery"
        todos = [_todo("pending work", "pending")]
        _patch_todos(monkeypatch, todos)
        st.reset(sid)
        for _ in range(10):
            st.record_turn(sid)
        # Force the stagnation streak to the threshold so recovery takes over.
        rows = [{"content": t_["content"], "status": t_["status"]} for t_ in todos]
        for _ in range(6):
            st.check_stagnation(sid, rows)

        injected: list[str] = []

        async def _capture(_self, _session_id: str, prompt: str) -> None:
            injected.append(prompt)

        monkeypatch.setattr(tc.PlanContinuationEnforcer, "_inject", _capture)

        await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))(sid))

        assert injected
        assert "[REMINDER: TODO TRACKING]" not in injected[0], (
            "the recovery directive carries its own todo guidance"
        )


# ===========================================================================
# The consecutive-continuation ceiling (turn-level hard cap)
# ===========================================================================

_STOP_MARKER = "[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]"


def _continuation_turn_state(session_id: str = _SID) -> dict:
    """A turn's state as it looks when the GATE's own directive drove it.

    The injected directive is the last HumanMessage and carries the enforcer's
    origin tag — which is exactly what makes the turn a continuation (and
    therefore what must NOT reset the budget).
    """
    state = _state(session_id)
    state["messages"] = [
        HumanMessage(
            content="[SYSTEM DIRECTIVE: TODO CONTINUATION] keep going",
            metadata={"origin": "todo_continuation", "internal": True},
        )
    ]
    return state


class TestContinuationBudgetState:
    """Pure tracker state: the counter, the latch, and reset()."""

    def test_confirmed_injections_count_and_the_reset_clears(self):
        sid = "s-budget"
        st.reset(sid)
        assert st.continuation_turns(sid) == 0
        for _ in range(3):
            st.mark_injected(sid)

        assert st.continuation_turns(sid) == 3

        st.reset_continuation_turns(sid)

        assert st.continuation_turns(sid) == 0
        assert st.is_stopped(sid) is False

    def test_the_latch_rides_with_the_counter(self):
        sid = "s-budget-latch"
        st.reset(sid)
        st.mark_stopped(sid)
        assert st.is_stopped(sid) is True

        st.reset_continuation_turns(sid)

        assert st.is_stopped(sid) is False

    def test_a_full_reset_clears_the_budget_too(self):
        sid = "s-budget-full"
        st.reset(sid)
        st.mark_injected(sid)
        st.mark_stopped(sid)

        st.reset(sid)

        assert st.continuation_turns(sid) == 0
        assert st.is_stopped(sid) is False

    def test_the_cap_comes_from_the_config(self):
        from config.features import TODOLIST_INFRA

        assert st.continuation_cap() == TODOLIST_INFRA["max_continuation_turns"]
        assert st.continuation_cap() >= 1


class TestContinuationCapEnforcement:
    """The gate's turn-end behaviour around the ceiling."""

    @pytest.mark.asyncio
    async def test_a_confirmed_injection_counts_the_turn(
        self, monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
    ) -> None:
        _patch_todos(monkeypatch, [_todo("build api", "pending")])

        await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

        assert len(spy_auto_turn) == 1
        assert st.continuation_turns(_SID) == 1

    @pytest.mark.asyncio
    async def test_an_undelivered_directive_does_not_count(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No trigger registered (no server assembled) → nothing was delivered."""
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)

        await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

        assert st.continuation_turns(_SID) == 0

    @pytest.mark.asyncio
    async def test_a_continuation_turn_keeps_the_count(
        self, monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
    ) -> None:
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        st._continuation_turns[_SID] = 2

        await tc.PlanContinuationEnforcer().aafter_agent(
            as_any(as_state(_continuation_turn_state))()
        )

        assert len(spy_auto_turn) == 1
        assert st.continuation_turns(_SID) == 3

    @pytest.mark.asyncio
    async def test_a_real_user_turn_resets_the_count_and_the_latch(
        self, monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
    ) -> None:
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        st._continuation_turns[_SID] = 5
        st.mark_stopped(_SID)

        # A user turn (no continuation marker): the budget AND the latch clear,
        # so the gate is free to act on the plan again.
        await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

        assert st.continuation_turns(_SID) == 1, (
            "reset to 0 by the user turn, +1 for this directive"
        )
        assert st.is_stopped(_SID) is False

    @pytest.mark.asyncio
    async def test_a_subagent_completion_turn_resets_the_count(
        self, monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
    ) -> None:
        """A completion is a NEW event, not a continuation — the budget restarts."""
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        st._continuation_turns[_SID] = 4
        state = _state()
        state["messages"] = [
            HumanMessage(
                content="[subagent:run-1] child finished",
                metadata={"internal": True, "provenance": "subagent_completion"},
            )
        ]

        await tc.PlanContinuationEnforcer().aafter_agent(as_state(state))

        assert st.continuation_turns(_SID) == 1

    @pytest.mark.asyncio
    async def test_the_cap_injects_the_stop_directive_and_latches(
        self, monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
    ) -> None:
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        monkeypatch.setattr(st, "continuation_cap", lambda: 3)
        st._continuation_turns[_SID] = 3

        await tc.PlanContinuationEnforcer().aafter_agent(
            as_any(as_state(_continuation_turn_state))()
        )

        assert len(spy_auto_turn) == 1
        content = spy_auto_turn[0][1].content
        assert _STOP_MARKER in content
        assert "3/3 continuation turns" in content
        assert "build api" in content
        assert "stop" in content.lower()
        # Same injector provenance as every other directive.
        assert spy_auto_turn[0][1].metadata.get("origin") == "todo_continuation"
        assert st.is_stopped(_SID) is True
        # The stop directive itself was confirmed delivered → it counts.
        assert st.continuation_turns(_SID) == 4

    @pytest.mark.asyncio
    async def test_the_latched_session_stays_silent(
        self, monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
    ) -> None:
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        st._continuation_turns[_SID] = 4
        st.mark_stopped(_SID)

        await tc.PlanContinuationEnforcer().aafter_agent(
            as_any(as_state(_continuation_turn_state))()
        )

        assert spy_auto_turn == []
        assert st.continuation_turns(_SID) == 4, "silence delivers nothing"

    @pytest.mark.asyncio
    async def test_the_cap_outranks_stagnation_recovery(
        self, monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
    ) -> None:
        """At the ceiling the stop directive wins; recovery would just extend it."""
        todos = [_todo("build api", "pending")]
        _patch_todos(monkeypatch, todos)
        monkeypatch.setattr(st, "continuation_cap", lambda: 2)
        st._continuation_turns[_SID] = 2
        rows = [{"content": t["content"], "status": t["status"]} for t in todos]
        for _ in range(6):  # saturate the stagnation streak
            st.check_stagnation(_SID, rows)

        await tc.PlanContinuationEnforcer().aafter_agent(
            as_any(as_state(_continuation_turn_state))()
        )

        assert len(spy_auto_turn) == 1
        assert _STOP_MARKER in spy_auto_turn[0][1].content
        assert _RECOVERY_MARKER not in spy_auto_turn[0][1].content

    @pytest.mark.asyncio
    async def test_a_refused_stop_directive_is_retried_not_latched(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A trigger that raises leaves the latch open — the gate must retry."""
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        monkeypatch.setattr(st, "continuation_cap", lambda: 3)
        st._continuation_turns[_SID] = 3
        calls: list[str] = []

        async def _refuse(session_key: str, injection: HumanMessage) -> object:
            calls.append(session_key)
            raise RuntimeError("session is busy")

        hooks.register(hooks.MAYBE_TRIGGER_AUTO_TURN, _refuse)
        try:
            await tc.PlanContinuationEnforcer().aafter_agent(
                as_any(as_state(_continuation_turn_state))()
            )
        finally:
            hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)

        assert calls, "the gate tried to deliver the stop directive"
        assert st.is_stopped(_SID) is False, "a refused stop must stay retryable"
        assert st.continuation_turns(_SID) == 3, "nothing was confirmed delivered"

    @pytest.mark.asyncio
    async def test_a_trigger_that_answers_busy_counts_as_no_delivery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """BUSY / ALREADY_PENDING is a refusal, not a delivery (no phantom budget)."""
        _patch_todos(monkeypatch, [_todo("build api", "pending")])
        monkeypatch.setattr(st, "continuation_cap", lambda: 3)
        st._continuation_turns[_SID] = 3

        class _Refused:
            outcome = "already_pending"

        async def _refuse(session_key: str, injection: HumanMessage) -> object:
            return _Refused()

        hooks.register(hooks.MAYBE_TRIGGER_AUTO_TURN, _refuse)
        try:
            await tc.PlanContinuationEnforcer().aafter_agent(
                as_any(as_state(_continuation_turn_state))()
            )
        finally:
            hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)

        assert st.is_stopped(_SID) is False, "a refused stop must stay retryable"
        assert st.continuation_turns(_SID) == 3
        assert _SID not in st._last_inject_time, "a refusal must not arm the cooldown"


# ============================================================================
# (h) final-verification reminder (one prompt per completed plan, no gate)
# ============================================================================

import agent.middlewares.summarization.background_reviews as _review_mod  # noqa: E402

_REMINDER_MARKER = "[SYSTEM DIRECTIVE: FINAL VERIFICATION CHECK]"


@pytest.fixture(autouse=True)
def _clear_reminder_throttle():
    tc._reminded_plans.clear()
    yield
    tc._reminded_plans.clear()


@pytest.fixture()
def extraction_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    forked: list[str] = []

    async def _record(session_id: str) -> None:
        forked.append(session_id)

    monkeypatch.setattr(_review_mod, "maybe_trigger_skill_review", _record)
    return forked


@pytest.mark.asyncio
async def test_a_completed_plan_gets_one_verification_reminder(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list, extraction_spy: list
) -> None:
    _patch_todos(monkeypatch, [_todo("a", "completed"), _todo("b", "completed")])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    assert _REMINDER_MARKER in spy_auto_turn[0][1].content
    assert "git diff" in spy_auto_turn[0][1].content
    assert st.continuation_turns(_SID) == 0, "the reminder is not a continuation turn"
    assert extraction_spy == [], "extraction waits for the reminder turn to end"


@pytest.mark.asyncio
async def test_the_reminder_is_not_repeated_for_the_same_plan(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list, extraction_spy: list
) -> None:
    _patch_todos(monkeypatch, [_todo("a", "completed")])
    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())
    st.reset(_SID)

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    assert extraction_spy == [_SID]


@pytest.mark.asyncio
async def test_a_changed_plan_earns_a_new_reminder(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [_todo("a", "completed")])
    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())
    st.reset(_SID)

    _patch_todos(monkeypatch, [_todo("a", "completed"), _todo("b", "completed")])
    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 2
    assert _REMINDER_MARKER in spy_auto_turn[1][1].content


@pytest.mark.asyncio
async def test_an_open_flow_skips_the_reminder(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _patch_todos(monkeypatch, [_todo("a", "completed")])
    _patch_flows(monkeypatch, [_flow([_step("s1", "ready")])])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    assert _REMINDER_MARKER not in spy_auto_turn[0][1].content
    assert "TaskFlow board" in spy_auto_turn[0][1].content


@pytest.mark.asyncio
async def test_a_refused_reminder_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_todos(monkeypatch, [_todo("a", "completed")])

    class _Refused:
        outcome = "already_pending"

    calls: list[str] = []

    async def _refuse(session_key: str, injection: HumanMessage) -> object:
        calls.append(session_key)
        return _Refused()

    hooks.register(hooks.MAYBE_TRIGGER_AUTO_TURN, _refuse)
    try:
        await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())
    finally:
        hooks.unregister(hooks.MAYBE_TRIGGER_AUTO_TURN)

    assert calls, "the gate tried to deliver the reminder"
    assert _SID not in tc._reminded_plans, "a refused reminder must be retried"


@pytest.mark.asyncio
async def test_an_absent_auto_turn_channel_still_extracts(
    monkeypatch: pytest.MonkeyPatch, extraction_spy: list
) -> None:
    """Headless / eval runs register no trigger: the reminder can never land.

    Returning early there stranded the extraction behind an undeliverable
    reminder, so a finished plan was never handed to the skill-review fork.
    """
    assert hooks.resolve(hooks.MAYBE_TRIGGER_AUTO_TURN) is None
    _patch_todos(monkeypatch, [_todo("a", "completed"), _todo("b", "completed")])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert extraction_spy == [_SID], "the completed plan must still be extracted"
    assert _SID not in tc._reminded_plans, "no reminder was recorded as delivered"


# ============================================================================
# (h) the SYSTEM verify todo: wait, drive, and the exhausted escape
# ============================================================================


def _verify_todo(status: str = "pending", **extra: Any) -> dict:
    return {
        "content": "[VERIFY] run acceptance with a reviewer",
        "status": status,
        "priority": "high",
        "metadata": {"kind": "verify", "auto_inserted": True},
        **extra,
    }


def _stub_verify(
    monkeypatch: pytest.MonkeyPatch,
    *,
    state: str,
    respawns: int = 0,
    exhausted: bool = False,
) -> dict[str, Any]:
    """Stub the service seams the gate reads for a verify todo."""
    from agent.tools.todolist import service as todo_service

    calls: dict[str, Any] = {"set": [], "exhausted": exhausted}
    monkeypatch.setattr(todo_service, "is_verify_todo", lambda todo: bool(todo.get("metadata")))
    monkeypatch.setattr(todo_service, "verify_subagent_state", lambda _todo: state)
    monkeypatch.setattr(todo_service, "verify_respawns", lambda _todo: respawns)
    monkeypatch.setattr(
        todo_service, "verify_budget_exhausted", lambda _sid: bool(calls["exhausted"])
    )

    async def _set(_sid: str, value: bool) -> None:
        calls["set"].append(value)
        calls["exhausted"] = value

    monkeypatch.setattr(todo_service, "set_verify_budget_exhausted", _set)
    return calls


@pytest.mark.asyncio
async def test_a_running_reviewer_is_a_wait_not_a_continuation(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _stub_verify(monkeypatch, state="running")
    _patch_todos(
        monkeypatch,
        [_todo("done work", "completed"), _verify_todo(subagent_id="reviewer-1")],
    )

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert spy_auto_turn == []


@pytest.mark.asyncio
async def test_a_finished_reviewer_drives_the_report_read(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _stub_verify(monkeypatch, state="finished")
    _patch_todos(
        monkeypatch,
        [_todo("done work", "completed"), _verify_todo(subagent_id="reviewer-1")],
    )

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    prompt = spy_auto_turn[0][1].content
    assert _CONTINUATION_MARKER in prompt
    assert "[VERIFY TODO]" in prompt
    assert "read its report" in prompt


@pytest.mark.asyncio
async def test_a_failed_reviewer_is_reported_as_not_passed(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """A run that ended without an OK verdict must not read as an approval."""
    _stub_verify(monkeypatch, state="failed")
    _patch_todos(
        monkeypatch,
        [_todo("done work", "completed"), _verify_todo(subagent_id="reviewer-1")],
    )

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    prompt = spy_auto_turn[0][1].content
    assert _CONTINUATION_MARKER in prompt
    assert "did NOT finish successfully" in prompt
    assert "must not be treated as a pass" in prompt
    assert "A reviewer finished: read its report and act on it." not in prompt


@pytest.mark.asyncio
async def test_a_missing_reviewer_asks_for_the_spawn(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _stub_verify(monkeypatch, state="none")
    _patch_todos(monkeypatch, [_todo("done work", "completed"), _verify_todo()])

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    assert "No reviewer is linked yet" in spy_auto_turn[0][1].content


@pytest.mark.asyncio
async def test_no_reviewer_escape_after_the_configured_turns(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """A verify todo that never gets a reviewer must not loop forever.

    The re-spawn budget cannot fire when nothing was ever spawned, so the
    "subagents are forbidden/unavailable" shape needs its own bounded escape:
    verify yourself, then cancel (recorded as NOT verified).
    """
    calls = _stub_verify(monkeypatch, state="none")
    _patch_todos(monkeypatch, [_todo("done work", "completed"), _verify_todo()])

    enforcer = tc.PlanContinuationEnforcer()
    await enforcer.aafter_agent(as_any(as_state(_state))())
    assert len(spy_auto_turn) == 1
    assert "No reviewer is linked yet" in spy_auto_turn[0][1].content
    assert calls["set"] == []
    assert st.verify_no_reviewer_turns(_SID) == 1

    await enforcer.aafter_agent(as_any(as_state(_state))())
    assert len(spy_auto_turn) == 2
    body = spy_auto_turn[1][1].content
    assert "[SYSTEM DIRECTIVE: VERIFY WITHOUT A REVIEWER]" in body
    assert "Do not spawn one now" in body
    assert calls["set"] == [True]
    assert st.verify_no_reviewer_turns(_SID) == 2


@pytest.mark.asyncio
async def test_a_linked_reviewer_resets_the_no_reviewer_streak(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _stub_verify(monkeypatch, state="none")
    _patch_todos(monkeypatch, [_todo("done work", "completed"), _verify_todo()])
    enforcer = tc.PlanContinuationEnforcer()

    await enforcer.aafter_agent(as_any(as_state(_state))())
    assert st.verify_no_reviewer_turns(_SID) == 1

    _stub_verify(monkeypatch, state="running")
    _patch_todos(
        monkeypatch,
        [_todo("done work", "completed"), _verify_todo(subagent_id="reviewer-1")],
    )
    await enforcer.aafter_agent(as_any(as_state(_state))())
    assert st.verify_no_reviewer_turns(_SID) == 0


@pytest.mark.asyncio
async def test_reopened_work_resets_the_no_reviewer_streak(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    """Re-opening a work todo starts a new phase: the streak must not carry over."""
    _stub_verify(monkeypatch, state="none")
    _patch_todos(monkeypatch, [_todo("done work", "completed"), _verify_todo()])
    enforcer = tc.PlanContinuationEnforcer()

    await enforcer.aafter_agent(as_any(as_state(_state))())
    assert st.verify_no_reviewer_turns(_SID) == 1

    _patch_todos(monkeypatch, [_todo("reopened", "pending"), _verify_todo()])
    await enforcer.aafter_agent(as_any(as_state(_state))())
    assert st.verify_no_reviewer_turns(_SID) == 0


@pytest.mark.asyncio
async def test_the_respawn_budget_offers_the_exhausted_escape(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    calls = _stub_verify(monkeypatch, state="finished", respawns=2)
    _patch_todos(
        monkeypatch,
        [_todo("done work", "completed"), _verify_todo(subagent_id="reviewer-2")],
    )

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert len(spy_auto_turn) == 1
    assert "[SYSTEM DIRECTIVE: VERIFY BUDGET EXHAUSTED]" in spy_auto_turn[0][1].content
    assert calls["set"] == [True]


@pytest.mark.asyncio
async def test_the_exhausted_flag_latches_the_gate_silent(
    monkeypatch: pytest.MonkeyPatch, spy_auto_turn: list
) -> None:
    _stub_verify(monkeypatch, state="finished", respawns=2, exhausted=True)
    _patch_todos(
        monkeypatch,
        [_todo("done work", "completed"), _verify_todo(subagent_id="reviewer-2")],
    )

    await tc.PlanContinuationEnforcer().aafter_agent(as_any(as_state(_state))())

    assert spy_auto_turn == []
