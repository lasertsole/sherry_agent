"""Plan/Replan loop closure: the planner, the replanner and the goal gate."""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

import json
from types import SimpleNamespace

import pytest
from pydantic import PrivateAttr
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agent.tools.taskflow.config import StepStatus
from agent.tools.taskflow.registry import store_sqlite
import importlib

# The package re-exports each StructuredTool under its module's name, so the
# MODULES (where the helpers live) must be imported by path.
finish_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_finish")
plan_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_plan")
replan_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_replan")
from agent.tools.taskflow.tools._shared import new_step, step_status

pytestmark = [pytest.mark.unit]

_SESSION = "sess-loop"


class _FakeLLM(GenericFakeChatModel):
    """Scripted chat model: one answer per call, with prompt capture.

    The gate now runs the taskflow model inside a light fork (``create_agent``),
    so the fake must be a real chat model: it skips tool binding (scripted
    answers only) and records every prompt for assertions.
    """

    _prompts: list[list] = PrivateAttr(default_factory=list)

    def __init__(self, answer: str) -> None:
        super().__init__(messages=iter([AIMessage(content=answer) for _ in range(64)]))

    @property
    def prompts(self) -> list[list]:
        return self._prompts

    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        return self

    async def ainvoke(self, messages, config=None, **kwargs):
        self._prompts.append(messages)
        return await super().ainvoke(messages, config=config, **kwargs)


@pytest.fixture()
def planner(monkeypatch):
    def _install(answer) -> _FakeLLM:
        llm = _FakeLLM(answer if isinstance(answer, str) else json.dumps(answer))
        monkeypatch.setattr("models.build_taskflow_llm", lambda **_kw: llm)
        return llm

    return _install


@pytest.fixture(autouse=True)
def _stable_caller_system_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep Gate C Phase 2 prompt inheritance deterministic in unit tests."""
    monkeypatch.setattr(
        "agent.middlewares.system_prompt.core._get_and_reload_system_prompt",
        lambda _session_id: "CALLER SYSTEM PROMPT",
    )


@pytest.fixture()
def fork_verdict(monkeypatch: pytest.MonkeyPatch):
    """Stub the fork itself and capture the exact kwargs passed by the gate."""

    def _install(answer: str) -> list[dict]:
        calls: list[dict] = []

        async def _fake_fork(**kwargs) -> SimpleNamespace:
            calls.append(kwargs)
            return SimpleNamespace(result_text=answer)

        monkeypatch.setattr("models.build_taskflow_llm", lambda **_kw: object())
        monkeypatch.setattr("agent.fork.fork_agent", _fake_fork)
        return calls

    return _install


async def _seed_flow(flow_id: str, steps: list[dict], *, description: str = "goal") -> None:
    await store_sqlite.create_flow(
        flow_id,
        {"description": description, "steps": steps, "results": []},
        session_id=_SESSION,
    )


# ---------------------------------------------------------------------------
# an empty planner answer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_empty_planner_answer_creates_no_flow(planner, isolated_db):
    """An empty answer is refused by the parser — never persisted as a 0-step
    flow that could not be re-planned under the same id."""
    planner("[]")

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="ship the report", flow_id="flow-empty", session_id=_SESSION
    )

    assert out.startswith("Error: plan generation failed"), out
    assert await store_sqlite.get_flow("flow-empty", _SESSION) is None


@pytest.mark.asyncio
async def test_plan_carries_the_original_user_task_to_planner_and_flow(
    planner, isolated_db, monkeypatch
):
    """A short main-agent goal must not erase the real user requirements."""
    source = (
        "name_mapping gains `aliases` and `alias_style`; "
        "Multi-key conflicts raise ExtraFieldsLoadError."
    )
    monkeypatch.setattr(
        "agent.tools.taskflow.tools._source_task.read_current_user_task",
        lambda _session_id: source,
    )
    llm = planner([{"step_id": "step-1", "task": "implement aliases", "depends_on": []}])

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="add alias support", flow_id="flow-source", session_id=_SESSION
    )

    assert "Error" not in out, out
    planner_prompt = str(llm.prompts[-1][1]["content"])
    assert "Original user request" in planner_prompt
    assert "alias_style" in planner_prompt
    assert "Never narrow a general syntax" in str(llm.prompts[-1][0]["content"])
    assert "TestAgent_" in str(llm.prompts[-1][0]["content"])
    assert "Verification/test-only work is NOT a separate step" in str(
        llm.prompts[-1][0]["content"]
    )
    assert '"auto": false' in str(llm.prompts[-1][0]["content"])
    system_prompt = str(llm.prompts[-1][0]["content"])
    assert "Preserve the original request's LITERAL semantics" in system_prompt
    assert "do NOT invent semantic" in system_prompt
    flow = await store_sqlite.get_flow("flow-source", _SESSION)
    assert flow is not None
    assert flow["state"]["source_task"] == source


@pytest.mark.asyncio
async def test_planning_into_an_existing_empty_flow_names_the_way_out(planner, isolated_db):
    """A 0-step flow created by taskflow(action='create') under the same id
    used to answer every plan retry with "already planned: steps: 0"."""
    await store_sqlite.create_flow(
        "flow-empty-existing",
        {"description": "goal", "steps": [], "results": []},
        session_id=_SESSION,
    )
    planner("[]")

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="ship the report", flow_id="flow-empty-existing", session_id=_SESSION
    )

    assert "has 0 steps" in out and "update_steps" in out, out


# ---------------------------------------------------------------------------
# transitive invalidation (senpi-task's amendRun idea)
# ---------------------------------------------------------------------------


def test_transitive_dependents_walks_the_whole_chain():
    steps = [
        new_step("a", "a"),
        new_step("b", "b", depends_on=["a"]),
        new_step("c", "c", depends_on=["b"]),
        new_step("d", "d"),
    ]

    assert replan_mod._transitive_dependents(steps, {"a"}) == {"b", "c"}


def test_transitive_dependents_terminates_on_a_cycle():
    steps = [
        new_step("a", "a", depends_on=["b"]),
        new_step("b", "b", depends_on=["a"]),
    ]

    assert replan_mod._transitive_dependents(steps, {"a"}) == {"a", "b"}


# ---------------------------------------------------------------------------
# taskflow_plan
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_dispatches_the_initial_ready_set_and_keeps_dependents_blocked(
    isolated_db, planner, _isolated_child_dispatch
):
    planner(
        [
            {"step_id": "step-1", "task": "collect", "depends_on": []},
            {"step_id": "step-2", "task": "write", "depends_on": ["step-1"]},
        ]
    )

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="ship the report", flow_id="flow-plan", session_id=_SESSION
    )

    assert "TaskFlow planned" in out, out
    assert "auto_dispatch: TaskFlow steps auto-dispatched" in out, out
    assert len(_isolated_child_dispatch) == 1, "only the no-dependency step starts"
    flow = await store_sqlite.get_flow("flow-plan", _SESSION)
    assert flow is not None
    steps = flow["state"]["steps"]
    assert [step["step_id"] for step in steps] == ["step-1", "step-2"]
    # No dependencies -> dispatched by the plan; with dependencies -> blocked.
    assert step_status(steps[0]) == StepStatus.DISPATCHED
    assert step_status(steps[1]) == StepStatus.BLOCKED


@pytest.mark.asyncio
async def test_plan_drops_dependencies_on_unknown_steps(
    isolated_db, planner, _isolated_child_dispatch
):
    planner([{"step_id": "step-1", "task": "x", "depends_on": ["ghost"]}])

    await tool_coroutine(plan_mod.taskflow_plan)(
        goal="g", flow_id="flow-ghost", session_id=_SESSION
    )

    flow = await store_sqlite.get_flow("flow-ghost", _SESSION)
    assert flow is not None
    step = flow["state"]["steps"][0]
    assert step["depends_on"] == []
    assert step_status(step) == StepStatus.DISPATCHED


@pytest.mark.asyncio
async def test_plan_returns_an_existing_non_terminal_flow_idempotently(isolated_db, planner):
    planner([{"step_id": "step-1", "task": "x"}])
    await _seed_flow("flow-dup", [new_step("step-1", "existing")])

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="g", flow_id="flow-dup", session_id=_SESSION
    )

    assert out.startswith("TaskFlow already planned (idempotent)"), out
    assert "flow_id=flow-dup" in out
    assert "nothing new was created" in out


@pytest.mark.asyncio
async def test_plan_generated_flow_id_is_stable_and_idempotent(isolated_db, planner):
    llm = planner([{"step_id": "step-1", "task": "x"}])

    first = await tool_coroutine(plan_mod.taskflow_plan)(goal="ship stable", session_id=_SESSION)
    assert first.startswith("TaskFlow planned"), first
    flow_id = first.split("flow_id=", 1)[1].split(",", 1)[0]

    second = await tool_coroutine(plan_mod.taskflow_plan)(goal="ship stable", session_id=_SESSION)

    assert second.startswith("TaskFlow already planned (idempotent)"), second
    assert f"flow_id={flow_id}" in second
    # The duplicate short-circuits BEFORE a second planner call.
    assert len(llm.prompts) == 1


@pytest.mark.asyncio
async def test_plan_generated_flow_ids_are_session_scoped(isolated_db, planner):
    planner([{"step_id": "step-1", "task": "x"}])

    first = await tool_coroutine(plan_mod.taskflow_plan)(goal="same goal", session_id="sess-a")
    second = await tool_coroutine(plan_mod.taskflow_plan)(goal="same goal", session_id="sess-b")

    id_a = first.split("flow_id=", 1)[1].split(",", 1)[0]
    id_b = second.split("flow_id=", 1)[1].split(",", 1)[0]
    assert id_a != id_b
    assert await store_sqlite.get_flow(id_a, "sess-a") is not None
    assert await store_sqlite.get_flow(id_b, "sess-b") is not None


@pytest.mark.asyncio
async def test_plan_terminal_flow_id_still_errors(isolated_db, planner):
    await _seed_flow("flow-done", [new_step("step-1", "x")])
    await store_sqlite.update_flow("flow-done", 1, session_id=_SESSION, status="done")

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="g", flow_id="flow-done", session_id=_SESSION
    )

    assert out.startswith("Error: flow_id 'flow-done' already exists and is terminal"), out


@pytest.mark.asyncio
async def test_plan_reports_a_planner_failure(isolated_db, planner):
    planner("not json at all")

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="g", flow_id="flow-bad", session_id=_SESSION
    )

    assert out.startswith("Error: plan generation failed")
    assert await store_sqlite.get_flow("flow-bad", _SESSION) is None


# ---------------------------------------------------------------------------
# taskflow_replan
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_replan_keeps_done_steps_and_replaces_the_rest(isolated_db, planner):
    done = new_step("step-1", "collect", status=StepStatus.DONE)
    failed = new_step("step-2", "broken", depends_on=["step-1"], status=StepStatus.FAILED)
    downstream = new_step("step-3", "after", depends_on=["step-2"], status=StepStatus.BLOCKED)
    await _seed_flow("flow-re", [done, failed, downstream])
    planner(
        [
            {"step_id": "step-2", "task": "fixed", "depends_on": ["step-1"]},
            {"step_id": "step-3", "task": "after", "depends_on": ["step-2"]},
        ]
    )

    out = await tool_coroutine(replan_mod.taskflow_replan)(
        flow_id="flow-re", reason="step-2 failed", blocked_step_id="step-2", session_id=_SESSION
    )

    assert "TaskFlow replanned" in out, out
    assert "replan=1/3" in out
    flow = await store_sqlite.get_flow("flow-re", _SESSION)
    assert flow is not None
    by_id = {s["step_id"]: s for s in flow["state"]["steps"]}
    assert step_status(by_id["step-1"]) == StepStatus.DONE  # kept
    assert by_id["step-2"]["task"] == "fixed"  # replaced
    assert flow["state"]["replan_count"] == 1


@pytest.mark.asyncio
async def test_replan_refuses_past_the_budget(isolated_db, planner):
    planner([{"step_id": "step-2", "task": "x", "depends_on": ["step-1"]}])
    done = new_step("step-1", "collect", status=StepStatus.DONE)
    failed = new_step("step-2", "broken", depends_on=["step-1"], status=StepStatus.FAILED)
    await _seed_flow("flow-max", [done, failed])
    for _ in range(replan_mod.REPLAN_MAX):
        flow = await store_sqlite.get_flow("flow-max", _SESSION)
        assert flow is not None
        state = dict(flow["state"])
        state["replan_count"] = int(state.get("replan_count") or 0) + 1
        await store_sqlite.update_flow(
            "flow-max", flow["expected_revision"], session_id=_SESSION, state=state
        )

    out = await tool_coroutine(replan_mod.taskflow_replan)(flow_id="flow-max", session_id=_SESSION)

    assert out.startswith("Error:")
    assert "taskflow(action='fail')" in out


@pytest.mark.asyncio
async def test_replan_keeps_in_flight_steps(isolated_db, planner):
    done = new_step("step-1", "collect", status=StepStatus.DONE)
    in_flight = new_step("step-2", "running", depends_on=["step-1"], status=StepStatus.DISPATCHED)
    in_flight["child_session_key"] = "child-live"
    await _seed_flow("flow-live", [done, in_flight])
    planner([{"step_id": "step-3", "task": "extra", "depends_on": ["step-1"]}])

    await tool_coroutine(replan_mod.taskflow_replan)(flow_id="flow-live", session_id=_SESSION)

    flow = await store_sqlite.get_flow("flow-live", _SESSION)
    assert flow is not None
    by_id = {s["step_id"]: s for s in flow["state"]["steps"]}
    assert step_status(by_id["step-2"]) == StepStatus.DISPATCHED
    assert by_id["step-2"]["child_session_key"] == "child-live"


# ---------------------------------------------------------------------------
# ``goal_satisfaction`` — the goal judge
# ---------------------------------------------------------------------------


def _flow_with_results(description: str = "ship it", *, steps: int = 3) -> dict:
    """A judged flow: a description, results, and enough steps for ``goal_satisfaction``.

    ``EVIDENCE_RECONCILIATION["min_steps"]`` skips the judge below that size — the
    small-flow case is pinned separately.
    """
    return {
        "flow_id": "f",
        "state": {
            "description": description,
            "steps": [{"step_id": f"s{i}"} for i in range(1, steps + 1)],
            "results": [{"step_id": "s1", "result": "done"}],
        },
    }


@pytest.mark.asyncio
async def test_goal_gate_passes_on_goal_met(planner):
    planner("GOAL_MET: the report is shipped")

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results()) is None


@pytest.mark.asyncio
async def test_goal_gate_rejects_and_points_at_replan(planner):
    planner("GOAL_NOT_MET: the appendix is missing")

    result = await finish_mod._goal_satisfaction_gate(_flow_with_results())

    assert result is not None
    assert "appendix" in result
    assert "taskflow(action='replan')" in result


@pytest.mark.asyncio
async def test_goal_gate_fails_open_on_a_judge_error(monkeypatch):
    def _boom(**_kwargs):
        raise RuntimeError("model down")

    monkeypatch.setattr("models.build_taskflow_llm", _boom)

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results()) is None


@pytest.mark.asyncio
async def test_goal_gate_skips_small_flows(planner):
    """Below ``min_steps`` the child-level CompletionJudge is the verdict."""
    planner("GOAL_NOT_MET: nope")

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results(steps=2)) is None


@pytest.mark.asyncio
async def test_goal_gate_skips_a_flow_without_a_description(planner):
    assert (
        await finish_mod._goal_satisfaction_gate({"state": {"results": [{"result": "x"}]}}) is None
    )


@pytest.mark.asyncio
async def test_goal_gate_honours_the_switch(monkeypatch, planner):
    monkeypatch.setitem(finish_mod.EVIDENCE_RECONCILIATION, "enabled", False)
    planner("GOAL_NOT_MET: nope")

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results()) is None


@pytest.mark.asyncio
async def test_goal_gate_injects_phase1_facts_into_the_prompt(planner):
    """The absorbed Gate E judges results in the light of Phase 1's ledger facts."""
    llm = planner("GOAL_MET: verified facts confirm the goal")
    phase1 = (
        "## Fact-Check Results (Phase 1)\n"
        "- Evidence rows: 2\n"
        "- Verified contradictions: 0\n"
        "- Unverified claims (advisory): 1"
    )

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results(), phase1) is None
    # The fork's graph sends a message list; the last entry is the user prompt.
    user_prompt = str(llm.prompts[-1][-1].content)
    assert "Fact-Check Results (Phase 1)" in user_prompt
    assert "Evidence rows: 2" in user_prompt
    assert "given the verified facts above" in user_prompt


@pytest.mark.asyncio
async def test_goal_gate_inherits_caller_prompt_and_configured_budget(fork_verdict, monkeypatch):
    """Phase 2 keeps the provider prefix cache and reads its budget from config."""
    monkeypatch.setitem(finish_mod.EVIDENCE_RECONCILIATION, "fork_max_turns", 7)
    calls = fork_verdict("GOAL_MET: ok")

    assert (
        await finish_mod._goal_satisfaction_gate(_flow_with_results(), session_id="sess-caller")
        is None
    )
    assert len(calls) == 1
    kwargs = calls[0]
    assert kwargs["session_id"] == "sess-caller"
    assert kwargs["system_prompt"].startswith("CALLER SYSTEM PROMPT")
    assert "TaskFlow Gate C Phase 2 verification" in kwargs["system_prompt"]
    assert kwargs["max_iterations"] == 7
    assert kwargs["sandbox"] is True
    assert "terminal" in kwargs["tool_gate"]._allowed_names
    assert "write_file" not in kwargs["tool_gate"]._allowed_names


@pytest.mark.asyncio
async def test_goal_gate_falls_back_when_caller_prompt_is_unavailable(fork_verdict, monkeypatch):
    def _boom(_session_id: str) -> str:
        raise RuntimeError("prompt store down")

    monkeypatch.setattr("agent.middlewares.system_prompt.core._get_and_reload_system_prompt", _boom)
    calls = fork_verdict("GOAL_MET: ok")

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results()) is None
    assert calls[0]["system_prompt"] == finish_mod._GOAL_GATE_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_goal_gate_accepts_json_pass(fork_verdict):
    fork_verdict(json.dumps({"verdict": "PASS", "reason": "all shipped"}))

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results()) is None


@pytest.mark.asyncio
async def test_goal_gate_rejects_json_fail_with_failed_steps(fork_verdict):
    fork_verdict(
        json.dumps(
            {
                "verdict": "FAIL",
                "reason": "appendix missing",
                "failed_steps": ["step-2"],
            }
        )
    )

    result = await finish_mod._goal_satisfaction_gate(_flow_with_results())

    assert result is not None
    assert "appendix missing" in result
    assert "step-2" in result
    assert "taskflow(action='replan')" in result


@pytest.mark.asyncio
async def test_goal_gate_accepts_fenced_json_fail(fork_verdict):
    fork_verdict('```json\n{"verdict": "FAIL", "reason": "tests failed", "failed_steps": []}\n```')

    result = await finish_mod._goal_satisfaction_gate(_flow_with_results())

    assert result is not None and "tests failed" in result


@pytest.mark.parametrize(
    ("answer", "rejected"),
    [
        ("GOAL_MET: legacy answer", False),
        ("GOAL_NOT_MET: legacy gap", True),
    ],
)
@pytest.mark.asyncio
async def test_goal_gate_keeps_legacy_text_verdicts(fork_verdict, answer, rejected):
    fork_verdict(answer)

    result = await finish_mod._goal_satisfaction_gate(_flow_with_results())

    assert (result is not None) is rejected
    if rejected:
        assert "legacy gap" in result


@pytest.mark.parametrize("answer", ["", "no verdict here", '{"verdict":"UNKNOWN"}'])
@pytest.mark.asyncio
async def test_goal_gate_fails_open_without_an_explicit_verdict(fork_verdict, answer):
    fork_verdict(answer)

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results()) is None


@pytest.mark.asyncio
async def test_goal_gate_fails_open_when_the_fork_raises(monkeypatch):
    async def _boom(**_kwargs):
        raise RuntimeError("fork crashed")

    monkeypatch.setattr("models.build_taskflow_llm", lambda **_kw: object())
    monkeypatch.setattr("agent.fork.fork_agent", _boom)

    assert await finish_mod._goal_satisfaction_gate(_flow_with_results()) is None


# ---------------------------------------------------------------------------
# Create/plan duplicate guard (Todo↔TaskFlow reference integrity, P2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_reports_a_similar_active_flow_and_ack_skips(isolated_db, planner):
    planner([{"step_id": "step-1", "task": "collect", "depends_on": []}])

    first = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="ship the quarterly report", flow_id="flow-dup-a", session_id=_SESSION
    )
    assert "TaskFlow planned" in first

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="ship the quarterly report", flow_id="flow-dup-b", session_id=_SESSION
    )
    assert "Possible duplicate" in out and "flow-dup-a" in out
    assert await store_sqlite.get_flow("flow-dup-b", _SESSION) is None

    acked = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="ship the quarterly report",
        flow_id="flow-dup-b",
        session_id=_SESSION,
        ack_dup=True,
    )
    assert "TaskFlow planned" in acked
    assert await store_sqlite.get_flow("flow-dup-b", _SESSION) is not None


@pytest.mark.asyncio
async def test_replan_auto_dispatches_new_ready_steps(
    isolated_db, planner, _isolated_child_dispatch
):
    """Replan starts its new ready steps just like plan/resume own waves."""
    done = new_step("step-1", "collect", status=StepStatus.DONE)
    failed = new_step("step-2", "broken", depends_on=["step-1"], status=StepStatus.FAILED)
    await _seed_flow("flow-re-auto", [done, failed])
    planner([{"step_id": "step-2", "task": "fixed", "depends_on": ["step-1"]}])

    out = await tool_coroutine(replan_mod.taskflow_replan)(
        flow_id="flow-re-auto",
        reason="step-2 failed",
        blocked_step_id="step-2",
        session_id=_SESSION,
    )

    assert "TaskFlow replanned" in out, out
    assert "auto_dispatched=[step-2]" in out, out
    assert len(_isolated_child_dispatch) == 1, _isolated_child_dispatch
    flow = await store_sqlite.get_flow("flow-re-auto", _SESSION)
    assert flow is not None
    step = next(s for s in flow["state"]["steps"] if s["step_id"] == "step-2")
    assert step_status(step) == StepStatus.DISPATCHED
    assert step.get("child_session_key")


@pytest.mark.asyncio
async def test_replan_can_opt_out_of_auto_dispatch(isolated_db, planner, _isolated_child_dispatch):
    done = new_step("step-1", "collect", status=StepStatus.DONE)
    failed = new_step("step-2", "broken", depends_on=["step-1"], status=StepStatus.FAILED)
    await _seed_flow("flow-re-manual", [done, failed])
    planner([{"step_id": "step-2", "task": "fixed", "depends_on": ["step-1"]}])

    out = await tool_coroutine(replan_mod.taskflow_replan)(
        flow_id="flow-re-manual",
        reason="step-2 failed",
        blocked_step_id="step-2",
        auto_dispatch=False,
        session_id=_SESSION,
    )

    assert "TaskFlow replanned" in out, out
    assert _isolated_child_dispatch == []
    flow = await store_sqlite.get_flow("flow-re-manual", _SESSION)
    assert flow is not None
    step = next(s for s in flow["state"]["steps"] if s["step_id"] == "step-2")
    assert step_status(step) == StepStatus.READY


@pytest.mark.asyncio
async def test_replan_preserves_auto_false_manual_checkpoint(
    isolated_db, planner, _isolated_child_dispatch
):
    done = new_step("step-1", "collect", status=StepStatus.DONE)
    failed = new_step("step-2", "broken", depends_on=["step-1"], status=StepStatus.FAILED)
    await _seed_flow("flow-re-checkpoint", [done, failed])
    planner(
        [
            {
                "step_id": "step-2",
                "task": "fixed after review",
                "depends_on": ["step-1"],
                "auto": False,
            }
        ]
    )

    out = await tool_coroutine(replan_mod.taskflow_replan)(
        flow_id="flow-re-checkpoint",
        reason="step-2 failed",
        blocked_step_id="step-2",
        session_id=_SESSION,
    )

    assert "TaskFlow replanned" in out, out
    assert "Manual dispatch checkpoint" in out, out
    assert _isolated_child_dispatch == []
    flow = await store_sqlite.get_flow("flow-re-checkpoint", _SESSION)
    assert flow is not None
    step = next(s for s in flow["state"]["steps"] if s["step_id"] == "step-2")
    assert step_status(step) == StepStatus.READY
    assert step["auto"] is False


class _SequenceLLM:
    """Scripted async planner returning one content string per invocation."""

    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.prompts: list[list] = []

    async def ainvoke(self, messages, config=None, **kwargs):
        self.prompts.append(messages)
        return SimpleNamespace(content=self.answers.pop(0))


def _install_sequence(monkeypatch, answers: list[str]) -> _SequenceLLM:
    llm = _SequenceLLM(answers)
    monkeypatch.setattr("models.build_taskflow_llm", lambda **_kw: llm)
    return llm


@pytest.mark.asyncio
async def test_plan_prompt_carries_hard_constraints(monkeypatch, isolated_db):
    source = (
        "Implement parser support.\n\n---\n"
        "- Do not modify test files and do not run `git commit`.\n"
    )
    monkeypatch.setattr(
        "agent.tools.taskflow.tools._source_task.read_current_user_task",
        lambda _session_id: source,
    )
    llm = _install_sequence(
        monkeypatch,
        [json.dumps([{"step_id": "step-1", "task": "Implement parser", "depends_on": []}])],
    )

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="implement parser", flow_id="flow-hard-prompt", session_id=_SESSION
    )

    assert "TaskFlow planned" in out, out
    user_prompt = str(llm.prompts[0][1]["content"])
    assert "Original user request" in user_prompt
    assert "Implement parser support." in user_prompt
    assert "Hard constraints (authoritative" in user_prompt
    assert "Do not modify test files" in user_prompt
    flow = await store_sqlite.get_flow("flow-hard-prompt", _SESSION)
    assert flow is not None and flow["state"]["source_task"] == source


@pytest.mark.asyncio
async def test_plan_validation_retries_once_and_accepts_corrected_plan(
    monkeypatch, isolated_db, _isolated_child_dispatch
):
    source = "Implement parser support.\n---\n- Do not run `git commit`.\n"
    monkeypatch.setattr(
        "agent.tools.taskflow.tools._source_task.read_current_user_task",
        lambda _session_id: source,
    )
    llm = _install_sequence(
        monkeypatch,
        [
            json.dumps([{"step_id": "step-1", "task": "Run git commit", "depends_on": []}]),
            json.dumps([{"step_id": "step-1", "task": "Implement parser", "depends_on": []}]),
        ],
    )

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="implement parser", flow_id="flow-retry-good", session_id=_SESSION
    )

    assert "TaskFlow planned" in out, out
    assert len(llm.prompts) == 2
    assert (
        "retry" in str(llm.prompts[1][1]["content"]).lower()
        or "rejected" in str(llm.prompts[1][1]["content"]).lower()
    )
    flow = await store_sqlite.get_flow("flow-retry-good", _SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["task"] == "Implement parser"
    assert len(_isolated_child_dispatch) == 1


@pytest.mark.asyncio
async def test_plan_retries_once_when_planner_returns_no_json(
    monkeypatch, isolated_db, _isolated_child_dispatch
):
    llm = _install_sequence(
        monkeypatch,
        [
            "I cannot produce a plan right now.",
            json.dumps([{"step_id": "step-1", "task": "Implement parser", "depends_on": []}]),
        ],
    )

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="implement parser", flow_id="flow-parse-retry", session_id=_SESSION
    )

    assert "TaskFlow planned" in out, out
    assert len(llm.prompts) == 2
    assert "not a valid JSON array" in str(llm.prompts[1][1]["content"])
    flow = await store_sqlite.get_flow("flow-parse-retry", _SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["task"] == "Implement parser"
    assert len(_isolated_child_dispatch) == 1


@pytest.mark.asyncio
async def test_plan_parse_failure_still_fails_closed_after_retry(monkeypatch, isolated_db):
    llm = _install_sequence(monkeypatch, ["not json", "still not json"])

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="implement parser", flow_id="flow-parse-bad", session_id=_SESSION
    )

    assert out.startswith("Error: plan generation failed"), out
    assert len(llm.prompts) == 2
    assert await store_sqlite.get_flow("flow-parse-bad", _SESSION) is None


@pytest.mark.asyncio
async def test_plan_validation_fails_closed_after_retry(
    monkeypatch, isolated_db, _isolated_child_dispatch
):
    source = "Implement parser support.\n---\n- Do not run `git commit`.\n"
    monkeypatch.setattr(
        "agent.tools.taskflow.tools._source_task.read_current_user_task",
        lambda _session_id: source,
    )
    llm = _install_sequence(
        monkeypatch,
        [
            json.dumps([{"step_id": "step-1", "task": "Run git commit", "depends_on": []}]),
            json.dumps([{"step_id": "step-1", "task": "Run git commit again", "depends_on": []}]),
        ],
    )

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="implement parser", flow_id="flow-retry-bad", session_id=_SESSION
    )

    assert out.startswith("Error: planner output violates task constraints"), out
    assert len(llm.prompts) == 2
    assert await store_sqlite.get_flow("flow-retry-bad", _SESSION) is None
    assert _isolated_child_dispatch == []


@pytest.mark.asyncio
async def test_plan_reduces_transitive_dependencies_before_chain_assignment(
    monkeypatch, isolated_db, _isolated_child_dispatch
):
    _install_sequence(
        monkeypatch,
        [
            json.dumps(
                [
                    {"step_id": "step-1", "task": "Implement part one", "depends_on": []},
                    {
                        "step_id": "step-2",
                        "task": "Implement part two",
                        "depends_on": ["step-1"],
                    },
                    {
                        "step_id": "step-3",
                        "task": "Implement part three",
                        "depends_on": ["step-1", "step-2"],
                    },
                ]
            )
        ],
    )

    out = await tool_coroutine(plan_mod.taskflow_plan)(
        goal="implement parser", flow_id="flow-reduce", session_id=_SESSION
    )

    assert "TaskFlow planned" in out, out
    flow = await store_sqlite.get_flow("flow-reduce", _SESSION)
    assert flow is not None
    steps = flow["state"]["steps"]
    assert steps[2]["depends_on"] == ["step-2"]
    assert steps[0]["chain_id"] == steps[1]["chain_id"] == steps[2]["chain_id"]
    assert [step["chain_position"] for step in steps] == ["head", "intermediate", "tail"]
    assert len(_isolated_child_dispatch) == 1


@pytest.mark.asyncio
async def test_replan_carries_hard_constraints_and_retries_validation(
    monkeypatch, isolated_db, _isolated_child_dispatch
):
    source = "Implement parser support.\n---\n- Do not run `git commit`.\n"
    await store_sqlite.create_flow(
        "flow-replan-guard",
        {
            "description": "implement parser",
            "steps": [new_step("step-1", "Implement parser", status=StepStatus.READY)],
            "results": [],
            "source_task": source,
        },
        session_id=_SESSION,
    )
    llm = _install_sequence(
        monkeypatch,
        [
            json.dumps([{"step_id": "step-1", "task": "Run git commit", "depends_on": []}]),
            json.dumps([{"step_id": "step-1", "task": "Implement parser", "depends_on": []}]),
        ],
    )

    out = await tool_coroutine(replan_mod.taskflow_replan)(
        flow_id="flow-replan-guard",
        reason="fix",
        auto_dispatch=False,
        session_id=_SESSION,
    )

    assert out.startswith("TaskFlow replanned"), out
    assert len(llm.prompts) == 2
    assert "Hard constraints (authoritative" in str(llm.prompts[0][1]["content"])
    flow = await store_sqlite.get_flow("flow-replan-guard", _SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["task"] == "Implement parser"
