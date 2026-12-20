"""Integrated smoke: CompletionJudge -> retry feedback -> Goal Loop -> Finish Gate.

One hermetic file drives the whole new quality-gate chain with a **stub
auxiliary LLM** (never the network):

* ``test_taskflow_judge_chain_and_finish_gate_smoke`` walks the real TaskFlow
  tools -- a child's persisted CompletionJudge FAILED verdict re-dispatches the
  step with the judge's feedback injected into the replacement task, a DONE
  then marks it done -- and then exercises each finish gate's reject and pass
  branch (``dag_completeness`` pending, ``unresolved_steps`` blocked,
  ``evidence_reconciliation`` failing/stale evidence).
* ``test_goal_loop_smoke`` drives ``_execute_subagent`` through two turns: the
  completion judge says CONTINUE (its continuation prompt becomes the next
  human turn) and then DONE, so the loop ends with the second turn's output.

Both tests assert the links actually fired: judge call counts, the injected
feedback / continuation text, the goal-loop turn count, and each gate verdict.
"""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

import sys
from pathlib import Path

import pytest

from agent.tools.subagent.spawn.completion_judge import CompletionVerdict
from agent.tools.taskflow import build_legacy_taskflow_tools
from agent.tools.taskflow.registry import store_sqlite
from agent.tools.pub_base.evidence_ledger import EvidenceLedger
from config.features import TASKFLOW_INFRA
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit]

SESSION = "sess-chain-smoke"
FLOW = "flow-chain-smoke"
FLOW_B = "flow-chain-smoke-blocked"

dispatch_mod = sys.modules["agent.tools.taskflow.tools._dispatch"]


class _Response:
    def __init__(self, content: str) -> None:
        self.content = content


class _ScriptedLLM:
    """A stub auxiliary LLM that answers with one scripted content string."""

    def __init__(self, content: str) -> None:
        self._content = content
        self.calls: list[list[dict]] = []

    async def ainvoke(self, messages: list[dict]) -> _Response:
        self.calls.append(messages)
        return _Response(self._content)


class _ScriptedLLMFactory:
    """``build_auxiliary_llm`` stand-in: the Nth judge call gets the Nth script.

    Each ``judge_completion`` invocation builds exactly one LLM and invokes it
    once, so advancing the script per build makes the sequence deterministic
    across separate judge calls. ``llms`` is the judge-invocation ledger --
    its length is the number of judge calls made.
    """

    def __init__(self, contents: list[str]) -> None:
        self._contents = list(contents)
        self.llms: list[_ScriptedLLM] = []

    def __call__(self, temperature: float | None = None) -> _ScriptedLLM:
        index = min(len(self.llms), len(self._contents) - 1)
        llm = _ScriptedLLM(self._contents[index])
        self.llms.append(llm)
        return llm


def _tools() -> dict:
    return {t.name: t for t in build_legacy_taskflow_tools()}


def _key_dispatch(keys: list[str], calls: list[str]):
    iterator = iter(keys)

    async def _dispatch(
        task: str,
        requester_session_key: str,
        label: str | None = None,
        **_kwargs: object,
    ) -> str:
        calls.append(task)
        return next(iterator)

    return _dispatch


@pytest.fixture()
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> type[EvidenceLedger]:
    """Redirect the shared evidence ledger into a per-test file."""
    monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(tmp_path / "evidence.db"))
    return EvidenceLedger


def _reset_ledger() -> None:
    base = str(EvidenceLedger.LEDGER_PATH)
    for suffix in ("", "-wal", "-shm"):
        Path(base + suffix).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_taskflow_judge_chain_and_finish_gate_smoke(
    isolated_db: Path,
    ledger: EvidenceLedger,
    monkeypatch: pytest.MonkeyPatch,
    seed_child_verdict,
):
    # Given the real tool family, a recording dispatch seam, and child runs whose
    # persisted CompletionJudge verdicts are FAILED first and DONE second.
    # This smoke deliberately walks several rejected finishes (evidence, stale
    # evidence) before the successful one; raise the real-failure budget so the
    # independent finish loop cannot auto-fail it mid-script.
    monkeypatch.setitem(TASKFLOW_INFRA, "finish_failure_limit", 10)
    dispatches: list[str] = []
    monkeypatch.setattr(
        dispatch_mod,
        "dispatch_child",
        _key_dispatch(["agent:main:subagent:c1", "agent:main:subagent:c2"], dispatches),
    )
    seed_child_verdict(
        "agent:main:subagent:c1",
        CompletionVerdict.FAILED.value,
        feedback="emit the PASS token",
    )
    seed_child_verdict(
        "agent:main:subagent:c2",
        CompletionVerdict.DONE.value,
        feedback="criteria met",
    )

    criteria = "output must contain PASS"
    tools = _tools()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=SESSION, flow_id=FLOW, description="chain smoke"
    )
    out = await tool_coroutine(tools["taskflow_run_task"])(
        flow_id=FLOW, task="write report", validation_criteria=criteria, session_id=SESSION
    )
    assert "dispatched" in out, out
    assert len(dispatches) == 1

    # ``dag_completeness`` reject: a dispatched step is not finishable.
    out = await tool_coroutine(tools["taskflow_finish"])(session_id=SESSION, flow_id=FLOW)
    assert out.startswith("Error: Cannot finish"), out
    assert "not done/blocked" in out, out

    # When the first result carries a FAILED verdict: the step is re-dispatched
    # and the judge's feedback rides along on the replacement task.
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION,
        flow_id=FLOW,
        child_session_key="agent:main:subagent:c1",
        result="no token",
    )
    assert "judge: FAILED RETRY (1/2)" in out, out
    assert len(dispatches) == 2
    assert "## Previous Attempt Feedback" in dispatches[1], dispatches[1]
    assert "emit the PASS token" in dispatches[1], dispatches[1]

    # When the replacement result carries a DONE verdict: the step is done.
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION,
        flow_id=FLOW,
        child_session_key="agent:main:subagent:c2",
        result="PASS token present",
    )
    assert "judge: PASS criteria met" in out, out
    flow = await store_sqlite.get_flow(FLOW, SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["status"] == "done"
    assert len(dispatches) == 2, "resume must not spawn beyond the judge retry"

    # ``evidence_reconciliation`` reject (failing evidence) — seeded under the STEP'S CHILD SESSION
    # with the flow stamp the spawn would carry.
    ledger.for_session("agent:main:subagent:c2").append(
        kind="test", command="pytest -q", status="failed", flow_id=FLOW
    )
    out = await tool_coroutine(tools["taskflow_finish"])(session_id=SESSION, flow_id=FLOW)
    assert "failing verification evidence" in out, out

    # ... ``evidence_reconciliation`` reject (stale evidence) ...
    _reset_ledger()
    state_register_mem.set_state("agent:main:subagent:c2", StateKey.FLOW_ID, FLOW)
    ledger.for_session("agent:main:subagent:c2").append(
        kind="test", command="pytest foo.py", status="passed", flow_id=FLOW
    )
    ledger.for_session("agent:main:subagent:c2").mark_stale_for_path("foo.py")
    out = await tool_coroutine(tools["taskflow_finish"])(session_id=SESSION, flow_id=FLOW)
    assert "stale evidence" in out, out
    state_register_mem.clear_session("agent:main:subagent:c2")

    # ... and all three gates pass: a clean ledger admits the finish.
    _reset_ledger()
    out = await tool_coroutine(tools["taskflow_finish"])(
        session_id=SESSION,
        flow_id=FLOW,
        summary="chain smoke done",
    )
    assert "TaskFlow finished" in out and "status=done" in out, out

    # ``unresolved_steps`` reject: a blocked step cannot be finished.
    await store_sqlite.create_flow(
        FLOW_B,
        {
            "description": "blocked probe",
            "steps": [
                {
                    "step_id": "s1",
                    "task": "do s1",
                    "depends_on": [],
                    "status": "blocked",
                    "block_reason": "acceptance failed",
                }
            ],
            "results": [],
        },
        session_id=SESSION,
    )
    out = await tool_coroutine(tools["taskflow_finish"])(session_id=SESSION, flow_id=FLOW_B)
    assert out.startswith("Error: Cannot finish"), out
    assert "blocked" in out and "acceptance failed" in out, out


@pytest.mark.asyncio
async def test_goal_loop_smoke(monkeypatch: pytest.MonkeyPatch):
    # Lazy imports keep the subagent machinery out of the TaskFlow test above.
    import agent.tools.subagent.registry.lifecycle as lifecycle
    import agent.tools.subagent.spawn.completion_judge as completion_judge
    import agent.tools.subagent.spawn.core as spawn_core
    from agent.tools.subagent.types.registry import RunOutcomeStatus, SubagentRunRecord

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

    child = _FakeChildAgent(["turn-1 output", "turn-2 output"])
    completed: list = []

    async def _fake_build(**_: object) -> _FakeChildAgent:
        return child

    async def _fake_complete(
        run_id,
        outcome,
        result_text,
        expected_generation=None,
        handoff=None,
        judge_verdict=None,
        judge_feedback=None,
    ) -> None:
        completed.append((run_id, outcome, result_text, judge_verdict, judge_feedback))

    async def _noop(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(spawn_core, "_build_child_agent", _fake_build)
    monkeypatch.setattr(lifecycle, "complete_subagent_run", _fake_complete)
    monkeypatch.setattr(spawn_core, "fire_progress_hook", _noop)
    monkeypatch.setattr(spawn_core, "fire_ended_hook", _noop)
    # The subagent conftest's pub.func stub can shadow build_agent_config in a
    # whole-suite run; pin the seam when the stub is present.
    pub_func = sys.modules.get("pub.func")
    if pub_func is not None:
        monkeypatch.setattr(pub_func, "build_agent_config", lambda **_: {}, raising=False)

    judge_llm = _ScriptedLLMFactory(
        [
            '{"verdict": "continue", "reason": "tests not run", '
            '"continuation_prompt": "run pytest and report"}',
            '{"verdict": "done", "reason": "deliverable present"}',
        ]
    )
    monkeypatch.setattr(completion_judge, "build_auxiliary_llm", judge_llm)

    run = SubagentRunRecord(
        run_id="smoke-run",
        child_session_key="agent:main:subagent:smoke-child",
        requester_session_key="agent:main:session:test",
        task="produce the artifact",
        spawned_by="agent:main:session:test",
    )

    await spawn_core._execute_subagent(
        run=run,
        system_prompt="sys",
        user_message="produce the artifact",
        tools=[],
        timeout_seconds=0.0,
        goal_max_turns=3,
    )

    # The loop ran two turns: the judge's continuation prompt became turn 2.
    assert len(child.inputs) == 2, child.inputs
    assert child.inputs[1]["messages"][0].content == "run pytest and report"
    assert len(judge_llm.llms) == 2, "one completion-judge call per turn"
    assert completed[0][1].status == RunOutcomeStatus.OK
    assert completed[0][1].error is None
    assert completed[0][2] == "turn-2 output"
    # The final verdict is persisted on the run for TaskFlow resume to consume.
    assert completed[0][3] == CompletionVerdict.DONE.value
    assert completed[0][4] == "deliverable present"
