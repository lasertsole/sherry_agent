"""Subagent goal loop: verdicts, budget exhaustion, fail-open, pass-through."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid

import pytest

import agent.tools.subagent.registry.lifecycle as lifecycle
import agent.tools.subagent.spawn.completion_judge as completion_judge
import agent.tools.subagent.spawn.core as spawn_core
import agent.tools.subagent.spawn.lifecycle as spawn_lifecycle
from agent.tools.subagent.spawn.completion_judge import (
    CompletionJudgeResult,
    CompletionVerdict,
)
from agent.tools.subagent.types.registry import RunOutcomeStatus, SubagentRunRecord
from config.features import COMPLETION_JUDGE

pytestmark = [pytest.mark.unit]

_GOAL_TASK = "produce the artifact"


class _DictRegister:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], object] = {}

    def set_state(self, session_id: str, key: str, value: object) -> bool:
        self.values[(session_id, str(key))] = value
        return True

    def get_state(self, session_id: str, key: str, default: object = None) -> object:
        return self.values.get((session_id, str(key)), default)

    def delete_state(self, session_id: str, key: str) -> bool:
        return self.values.pop((session_id, str(key)), None) is not None


class _Msg:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeChildAgent:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.inputs: list[dict] = []

    async def ainvoke(self, input: dict, config: dict) -> dict:
        self.inputs.append(input)
        index = min(len(self.inputs) - 1, len(self.responses) - 1)
        return {"messages": [_Msg(self.responses[index])]}


def _make_run() -> SubagentRunRecord:
    return SubagentRunRecord(
        run_id=uuid.uuid4().hex[:12],
        child_session_key=f"agent:main:subagent:{uuid.uuid4().hex[:12]}",
        requester_session_key="agent:main:session:test",
        task=_GOAL_TASK,
        spawned_by="agent:main:session:test",
    )


def _install_deps(
    monkeypatch: pytest.MonkeyPatch,
    child: _FakeChildAgent,
    *,
    verification: dict | None = None,
) -> list:
    """Patch the child builder, completion seam, hooks, and fact checks."""
    captured: list = []

    async def _fake_build(**_: object) -> _FakeChildAgent:
        return child

    async def _fake_complete(
        run_id: str,
        outcome,
        result_text,
        expected_generation: int | None = None,
        handoff: dict | None = None,
        judge_verdict: str | None = None,
        judge_feedback: str | None = None,
    ) -> None:
        captured.append((run_id, outcome, result_text, handoff))

    async def _fake_verification(*_: object, **__: object) -> dict | None:
        return verification

    async def _noop(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(spawn_core, "_build_child_agent", _fake_build)
    monkeypatch.setattr(lifecycle, "complete_subagent_run", _fake_complete)
    monkeypatch.setattr(spawn_core, "fire_progress_hook", _noop)
    monkeypatch.setattr(spawn_core, "fire_ended_hook", _noop)
    monkeypatch.setattr(spawn_lifecycle, "_verification_for_run", _fake_verification)
    # The subagent conftest's pub.func stub is clobbered in whole-suite runs
    # (build_agent_config resolves to the module, not a callable); pin the seam.
    pub_func = sys.modules.get("pub.func")
    if pub_func is not None:
        monkeypatch.setattr(pub_func, "build_agent_config", lambda **_: {}, raising=False)
    return captured


def _install_judge(monkeypatch: pytest.MonkeyPatch, decisions: list[CompletionJudgeResult]):
    recorded: list[tuple[str, str]] = []
    iterator = iter(decisions)

    async def _fake(
        task_text: str,
        last_response: str,
        verification: dict | None = None,
        criteria: list[str] | None = None,
        acceptance: list[str] | None = None,
        **_: object,
    ):
        recorded.append((task_text, last_response))
        return next(iterator)

    monkeypatch.setattr(completion_judge, "judge_completion", _fake)
    return recorded


def _verification(*, hard_failure: bool = False, evidence_match: bool = True) -> dict:
    """Build the deterministic verification payload consumed by CompletionJudge."""
    return {
        "hard_failures": ["claimed file x is missing"] if hard_failure else [],
        "checks": {
            "1_evidence_match": ([{"claim": "file x", "status": "ok"}] if evidence_match else [])
        },
    }


def _done() -> CompletionJudgeResult:
    return CompletionJudgeResult(CompletionVerdict.DONE, "complete", "")


def _continue(prompt: str = "keep going") -> CompletionJudgeResult:
    return CompletionJudgeResult(CompletionVerdict.CONTINUE, "more work", prompt)


async def _run_goal(monkeypatch, run, child, *, goal_max_turns=5, verification=None) -> list:
    captured = _install_deps(monkeypatch, child, verification=verification)
    await spawn_core._execute_subagent(
        run=run,
        system_prompt="sys",
        user_message=_GOAL_TASK,
        tools=[],
        timeout_seconds=0.0,
        goal_max_turns=goal_max_turns,
    )
    return captured


@pytest.mark.asyncio
async def test_goal_loop_done_on_first_turn(monkeypatch: pytest.MonkeyPatch):
    run = _make_run()
    child = _FakeChildAgent(["turn-1 output"])
    recorded = _install_judge(monkeypatch, [_done()])

    captured = await _run_goal(monkeypatch, run, child)

    assert len(child.inputs) == 1
    assert len(recorded) == 1
    assert recorded[0][1] == "turn-1 output"
    assert captured[0][1].error is None
    assert captured[0][2] == "turn-1 output"


@pytest.mark.asyncio
async def test_goal_loop_skips_the_judge_when_the_first_turn_is_self_evident(
    monkeypatch: pytest.MonkeyPatch,
):
    """Verified claims + a real result: the judge adds nothing."""
    run = _make_run()
    child = _FakeChildAgent(["turn-1 output"])

    async def _boom(*_a, **_k):
        raise AssertionError("judge must not run when the first turn carries passing evidence")

    monkeypatch.setattr(completion_judge, "judge_completion", _boom)
    captured = await _run_goal(monkeypatch, run, child, verification=_verification())

    assert len(child.inputs) == 1
    assert captured[0][1].error is None
    assert captured[0][2] == "turn-1 output"


@pytest.mark.asyncio
async def test_the_evidence_shortcut_needs_a_clean_pass(monkeypatch: pytest.MonkeyPatch):
    """Only verified claims, not free text, can skip the first judge call."""
    assert spawn_core._first_turn_self_evident("done", _verification())
    assert not spawn_core._first_turn_self_evident("done", None)
    assert not spawn_core._first_turn_self_evident("done", _verification(evidence_match=False))
    assert not spawn_core._first_turn_self_evident("done", _verification(hard_failure=True))
    assert not spawn_core._first_turn_self_evident("", _verification())


@pytest.mark.asyncio
async def test_a_failing_first_turn_still_goes_to_the_judge(monkeypatch: pytest.MonkeyPatch):
    run = _make_run()
    child = _FakeChildAgent(["turn-1 output", "turn-2 output"])
    recorded = _install_judge(monkeypatch, [_continue("fix it"), _done()])

    captured = await _run_goal(
        monkeypatch, run, child, verification=_verification(hard_failure=True)
    )

    assert len(recorded) == 2
    assert captured[0][2] == "turn-2 output"


@pytest.mark.asyncio
async def test_goal_loop_continues_then_done(monkeypatch: pytest.MonkeyPatch):
    run = _make_run()
    child = _FakeChildAgent(["turn-1 output", "turn-2 output"])
    _install_judge(monkeypatch, [_continue("run the tests"), _done()])

    captured = await _run_goal(monkeypatch, run, child)

    assert len(child.inputs) == 2
    continuation = child.inputs[1]["messages"][0]
    assert continuation.content == "run the tests"
    assert captured[0][1].error is None
    assert captured[0][2] == "turn-2 output"


@pytest.mark.asyncio
async def test_goal_loop_budget_exhausted(monkeypatch: pytest.MonkeyPatch):
    run = _make_run()
    child = _FakeChildAgent(["turn-1 output", "turn-2 output"])
    recorded = _install_judge(monkeypatch, [_continue(), _continue(), _continue()])

    captured = await _run_goal(monkeypatch, run, child, goal_max_turns=2)

    assert len(child.inputs) == 2
    assert len(recorded) == 2
    outcome = captured[0][1]
    assert outcome.status == RunOutcomeStatus.BUDGET_EXHAUSTED
    assert outcome.error == "goal_loop_budget_exhausted"
    assert captured[0][2] == "turn-2 output"


@pytest.mark.asyncio
async def test_goal_loop_budget_of_one_is_single_turn(monkeypatch: pytest.MonkeyPatch):
    run = _make_run()
    child = _FakeChildAgent(["only turn"])

    async def _boom(*_a, **_k):
        raise AssertionError("judge must not run when the budget is one turn")

    monkeypatch.setattr(completion_judge, "judge_completion", _boom)
    captured = await _run_goal(monkeypatch, run, child, goal_max_turns=1)

    assert len(child.inputs) == 1
    assert captured[0][1].error is None


@pytest.mark.asyncio
async def test_the_master_switch_disables_the_goal_loop(monkeypatch: pytest.MonkeyPatch):
    """``COMPLETION_JUDGE["enabled"] = False`` beats every per-call budget."""
    run = _make_run()
    child = _FakeChildAgent(["only turn"])
    monkeypatch.setitem(COMPLETION_JUDGE, "enabled", False)

    async def _boom(*_a, **_k):
        raise AssertionError("judge must not run while the master switch is off")

    monkeypatch.setattr(completion_judge, "judge_completion", _boom)
    captured = await _run_goal(monkeypatch, run, child, goal_max_turns=5)

    assert len(child.inputs) == 1
    assert captured[0][1].error is None


# ---------------------------------------------------------------------------
# Parameter pass-through: schema -> spawn_subagent_direct -> lane -> executor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lane_wrapper_passes_goal_params(monkeypatch: pytest.MonkeyPatch):
    from agent.tools.subagent.registry import clear as clear_registry
    from agent.tools.subagent.registry import set_run

    captured: list = []

    async def _fake_execute(**kwargs: object) -> None:
        captured.append(kwargs)

    monkeypatch.setattr(spawn_core, "_execute_subagent", _fake_execute)
    clear_registry()
    try:
        run = _make_run()
        set_run(run)
        await spawn_core._execute_subagent_with_lane(
            run=run,
            system_prompt="sys",
            user_message=_GOAL_TASK,
            tools=[],
            timeout_seconds=0.0,
            goal_max_turns=3,
        )
    finally:
        clear_registry()

    assert captured[0]["goal_max_turns"] == 3


@pytest.mark.asyncio
async def test_spawn_direct_passes_goal_params(monkeypatch: pytest.MonkeyPatch):
    from agent.tools.subagent.registry import clear as clear_registry
    from agent.tools.subagent.spawn.core import spawn_subagent_direct

    captured: list = []

    async def _fake_lane(**kwargs: object) -> None:
        captured.append(kwargs)

    monkeypatch.setattr(spawn_core, "_execute_subagent_with_lane", _fake_lane)
    clear_registry()
    try:
        result = await spawn_subagent_direct(
            task=_GOAL_TASK,
            requester_session_key="agent:main:session:test",
            goal_max_turns=4,
        )
        await asyncio.sleep(0.01)
    finally:
        clear_registry()

    assert result.status == "accepted"
    assert captured[0]["goal_max_turns"] == 4


@pytest.mark.asyncio
async def test_spawn_direct_defaults_budget_from_config(monkeypatch: pytest.MonkeyPatch):
    from agent.tools.subagent.registry import clear as clear_registry
    from agent.tools.subagent.spawn.core import spawn_subagent_direct

    captured: list = []

    async def _fake_lane(**kwargs: object) -> None:
        captured.append(kwargs)

    monkeypatch.setattr(spawn_core, "_execute_subagent_with_lane", _fake_lane)
    monkeypatch.setitem(COMPLETION_JUDGE, "goal_max_turns", 7)
    clear_registry()
    try:
        await spawn_subagent_direct(
            task=_GOAL_TASK,
            requester_session_key="agent:main:session:test",
        )
        await asyncio.sleep(0.01)
    finally:
        clear_registry()

    assert captured[0]["goal_max_turns"] == 7


@pytest.mark.asyncio
async def test_sessions_spawn_schema_forwards_goal_params(monkeypatch: pytest.MonkeyPatch):
    from agent.tools.subagent.tools import sessions_spawn as sessions_spawn_module
    from agent.tools.subagent.spawn.core import SpawnResult

    captured: dict = {}

    async def _fake_spawn(**kwargs: object) -> SpawnResult:
        captured.update(kwargs)
        return SpawnResult(status="accepted", run_id="run-1", child_session_key="child-1")

    monkeypatch.setattr(sessions_spawn_module, "spawn_subagent_direct", _fake_spawn)
    tool = sessions_spawn_module.SessionsSpawnTool(session_id="s-1")

    await tool._arun(task=_GOAL_TASK, goal_max_turns=3)

    assert captured["goal_max_turns"] == 3


@pytest.mark.asyncio
async def test_the_child_handoff_reaches_completion(monkeypatch: pytest.MonkeyPatch):
    """The whole path: single-JSON envelope → parse handoff → complete_run(handoff=...)."""
    run = _make_run()
    answer = json.dumps(
        {
            "status": "completed",
            "summary": "done",
            "handoff": {
                "task_understanding": "mine",
                "discovered_hard_constraints": ["no net"],
                "locked_decisions": [],
                "failed_branches": [{"branch": "p", "failure_reason": "r"}],
            },
        }
    )
    child = _FakeChildAgent([answer])

    captured = await _run_goal(monkeypatch, run, child, goal_max_turns=1)

    assert captured[0][3] == {
        "task_understanding": "mine",
        "discovered_hard_constraints": ["no net"],
        "locked_decisions": [],
        "failed_branches": [{"branch": "p", "failure_reason": "r"}],
    }


@pytest.mark.asyncio
async def test_legacy_plain_text_without_handoff_completes_with_none(
    monkeypatch: pytest.MonkeyPatch,
):
    child = _FakeChildAgent(["plain legacy answer without a handoff"])

    captured = await _run_goal(monkeypatch, _make_run(), child, goal_max_turns=1)

    assert captured[0][3] is None


@pytest.mark.asyncio
async def test_verification_uses_the_child_s_bound_project_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    """CompletionJudge fact checks must not scan the sherry checkout root."""
    from agent.tools.taskflow import evidence_collector
    from runtime.session import project_dir as project_dir_mod

    run = _make_run()
    child_root = tmp_path / "child-workspace"
    child_root.mkdir()
    captured: dict[str, object] = {}

    def _read_project_dir(session_id: str | None):
        return child_root if session_id == run.child_session_key else None

    async def _fake_verify(handoff, chain, allowed, child_key, root):
        captured["child_key"] = child_key
        captured["root"] = root
        return {"hard_failures": []}

    monkeypatch.setattr(project_dir_mod, "read_project_dir", _read_project_dir)
    monkeypatch.setattr(evidence_collector, "verify_step_evidence", _fake_verify)

    result = await spawn_lifecycle._verification_for_run(run, {"success_steps": []}, None, None)

    assert result == {"hard_failures": []}
    assert captured["child_key"] == run.child_session_key
    assert captured["root"] == child_root


@pytest.mark.asyncio
async def test_verification_falls_back_to_spawned_cwd_before_process_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    from agent.tools.taskflow import evidence_collector
    from runtime.session import project_dir as project_dir_mod

    run = _make_run()
    spawned = tmp_path / "spawned"
    spawned.mkdir()
    run = run.model_copy(update={"spawned_cwd": str(spawned)})
    captured: dict[str, object] = {}

    async def _fake_verify(handoff, chain, allowed, child_key, root):
        captured["root"] = root
        return {}

    monkeypatch.setattr(project_dir_mod, "read_project_dir", lambda _sid: None)
    monkeypatch.setattr(evidence_collector, "verify_step_evidence", _fake_verify)

    await spawn_lifecycle._verification_for_run(run, None, None, None)

    assert captured["root"] == spawned


@pytest.mark.asyncio
async def test_execution_resets_continuation_budget_state(monkeypatch: pytest.MonkeyPatch):
    import runtime
    from runtime.session.state_keys import StateKey

    mem = _DictRegister()
    db = _DictRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    monkeypatch.setattr(runtime, "state_register_db", db)

    run = _make_run()
    key = run.child_session_key
    mem.set_state(key, StateKey.CONTINUATION_BOOST_COUNT, 2)
    mem.set_state(key, StateKey.CONTINUATION_BOOST_TOTAL, 55)
    mem.set_state(key, StateKey.CONTINUATION_TURN, True)

    await _run_goal(monkeypatch, run, _FakeChildAgent(["done"]), goal_max_turns=1)

    assert mem.get_state(key, StateKey.CONTINUATION_BOOST_COUNT) == 0
    assert mem.get_state(key, StateKey.CONTINUATION_BOOST_TOTAL) == 0
    assert mem.get_state(key, StateKey.CONTINUATION_TURN) is False


@pytest.mark.asyncio
async def test_goal_loop_continuation_marks_flag_and_boosts_budget(
    monkeypatch: pytest.MonkeyPatch,
):
    import runtime
    from runtime.session.state_keys import StateKey

    mem = _DictRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    run = _make_run()
    key = run.child_session_key
    mem.set_state(key, StateKey.ITERATION_BUDGET, 8)
    mem.set_state(key, StateKey.ITERATION_BUDGET_USED, 7)
    _install_judge(monkeypatch, [_continue("keep going"), _done()])

    seen_flags: list[bool] = []

    async def _invoke(msgs: list) -> dict:
        seen_flags.append(bool(mem.get_state(key, StateKey.CONTINUATION_TURN, False)))
        mem.set_state(key, StateKey.CONTINUATION_TURN, False)  # what before_agent does
        return {"messages": [_Msg("turn-2 output")]}

    result_text, outcome, judge = await spawn_lifecycle._run_goal_loop(
        run, _GOAL_TASK, "turn-1 output", _invoke, 5
    )

    assert result_text == "turn-2 output"
    assert outcome is None
    assert judge is not None and judge.verdict == CompletionVerdict.DONE
    assert seen_flags == [True]
    assert mem.get_state(key, StateKey.ITERATION_BUDGET) == 10
    assert mem.get_state(key, StateKey.ITERATION_BUDGET_USED) == 7
    assert mem.get_state(key, StateKey.CONTINUATION_BOOST_COUNT) == 1


@pytest.mark.asyncio
async def test_goal_loop_continuation_skips_boost_when_remaining_is_high(
    monkeypatch: pytest.MonkeyPatch,
):
    import runtime
    from runtime.session.state_keys import StateKey

    mem = _DictRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    run = _make_run()
    key = run.child_session_key
    mem.set_state(key, StateKey.ITERATION_BUDGET, 10)
    mem.set_state(key, StateKey.ITERATION_BUDGET_USED, 4)
    _install_judge(monkeypatch, [_continue("keep going"), _done()])

    async def _invoke(_msgs: list) -> dict:
        assert mem.get_state(key, StateKey.CONTINUATION_TURN) is True
        return {"messages": [_Msg("turn-2 output")]}

    result_text, outcome, _judge = await spawn_lifecycle._run_goal_loop(
        run, _GOAL_TASK, "turn-1 output", _invoke, 5
    )

    assert result_text == "turn-2 output"
    assert outcome is None
    assert mem.get_state(key, StateKey.ITERATION_BUDGET) == 10
    assert mem.get_state(key, StateKey.ITERATION_BUDGET_USED) == 4
    assert mem.get_state(key, StateKey.CONTINUATION_BOOST_COUNT, 0) == 0


@pytest.mark.asyncio
async def test_goal_loop_exhausted_without_boost_returns_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch,
):
    import runtime
    from runtime.session.state_keys import StateKey

    mem = _DictRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    run = _make_run()
    key = run.child_session_key
    mem.set_state(key, StateKey.ITERATION_BUDGET, 4)
    mem.set_state(key, StateKey.ITERATION_BUDGET_USED, 4)
    mem.set_state(key, StateKey.CONTINUATION_BOOST_COUNT, 3)
    _install_judge(monkeypatch, [_continue("keep going")])

    async def _must_not_invoke(*_args: object, **_kwargs: object):
        raise AssertionError("an exhausted continuation must not invoke the child again")

    result_text, outcome, judge = await spawn_lifecycle._run_goal_loop(
        run, _GOAL_TASK, "partial output", _must_not_invoke, 5
    )

    assert result_text == "partial output"
    assert outcome is not None
    assert outcome.status == RunOutcomeStatus.BUDGET_EXHAUSTED
    assert outcome.error == "goal_loop_budget_exhausted_no_boost"
    assert judge is not None and judge.verdict == CompletionVerdict.CONTINUE


@pytest.mark.asyncio
async def test_goal_loop_allows_judging_at_exact_budget_cap(monkeypatch: pytest.MonkeyPatch):
    import runtime
    from runtime.session.state_keys import StateKey

    mem = _DictRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    run = _make_run()
    mem.set_state(run.child_session_key, StateKey.ITERATION_BUDGET, 2)
    mem.set_state(run.child_session_key, StateKey.ITERATION_BUDGET_USED, 2)
    recorded = _install_judge(monkeypatch, [_done()])

    async def _must_not_invoke(*_args: object, **_kwargs: object):
        raise AssertionError("DONE at the exact cap needs no extra turn")

    result_text, outcome, judge = await spawn_lifecycle._run_goal_loop(
        run, _GOAL_TASK, "final output", _must_not_invoke, 5
    )

    assert result_text == "final output"
    assert outcome is None
    assert judge is not None and judge.verdict == CompletionVerdict.DONE
    assert len(recorded) == 1


@pytest.mark.asyncio
async def test_drifted_continuation_marks_continuation_flag(monkeypatch: pytest.MonkeyPatch):
    import runtime
    from runtime.session.state_keys import StateKey

    mem = _DictRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    run = _make_run()
    key = run.child_session_key
    mem.set_state(key, StateKey.ITERATION_BUDGET, 8)
    mem.set_state(key, StateKey.ITERATION_BUDGET_USED, 7)
    _install_judge(
        monkeypatch,
        [
            CompletionJudgeResult(
                CompletionVerdict.DRIFTED, "drifted", "", drift_correction="refocus"
            ),
            _done(),
        ],
    )
    seen_flags: list[bool] = []

    async def _invoke(_msgs: list) -> dict:
        seen_flags.append(bool(mem.get_state(key, StateKey.CONTINUATION_TURN, False)))
        mem.set_state(key, StateKey.CONTINUATION_TURN, False)
        return {"messages": [_Msg("turn-2 output")]}

    result_text, outcome, _judge = await spawn_lifecycle._run_goal_loop(
        run, _GOAL_TASK, "turn-1 output", _invoke, 5
    )

    assert result_text == "turn-2 output"
    assert outcome is None
    assert seen_flags == [True]
    assert mem.get_state(key, StateKey.ITERATION_BUDGET) == 10


@pytest.mark.asyncio
async def test_steer_marks_continuation_turn(monkeypatch: pytest.MonkeyPatch):
    import runtime
    from agent.tools.subagent.control.steer import _execute_steered_subagent
    from runtime.session.state_keys import StateKey

    mem = _DictRegister()
    db = _DictRegister()
    monkeypatch.setattr(runtime, "state_register_mem", mem)
    monkeypatch.setattr(runtime, "state_register_db", db)

    async def _noop_complete(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(
        "agent.tools.subagent.registry.lifecycle.complete_subagent_run", _noop_complete
    )
    pub_func = sys.modules.get("pub.func")
    if pub_func is not None:
        monkeypatch.setattr(pub_func, "build_agent_config", lambda **_: {}, raising=False)

    run = _make_run()
    seen_flags: list[bool] = []

    class _Agent:
        async def ainvoke(self, input, config):
            seen_flags.append(
                bool(mem.get_state(run.child_session_key, StateKey.CONTINUATION_TURN, False))
            )
            return {"messages": [_Msg("done")]}

    await _execute_steered_subagent(run, _Agent(), "[STEER] go", 0.0)

    assert seen_flags == [True]
