"""Subagent side of TaskFlow chain reuse: same-session runs, fork, schema level."""

from __future__ import annotations

import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agent.tools.subagent.config import get_config
from agent.tools.subagent.registry import clear as clear_registry
from agent.tools.subagent.registry.queries import find_runs_by_child_session_key
from agent.tools.subagent.spawn import core as spawn_core
from agent.tools.subagent.spawn import lifecycle as spawn_lifecycle
from agent.tools.subagent.spawn.core import spawn_subagent_direct
from agent.tools.subagent.types.registry import SubagentRunRecord

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


@pytest.fixture()
def _captured_lane(monkeypatch):
    captured: list[dict] = []

    async def _fake_lane(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(spawn_core, "_execute_subagent_with_lane", _fake_lane)
    monkeypatch.setattr(get_config(), "max_spawn_depth", 1)
    clear_registry()
    yield captured
    clear_registry()


def test_continuation_reuses_child_session_with_new_run_and_generation(_captured_lane):
    async def _go():
        first = await spawn_subagent_direct(
            task="step one",
            requester_session_key="agent:main:session:chain",
            existing_session_key="agent:main:subagent:existing",
            flow_id="flow-1",
            step_id="step-1",
            chain_id="chain:step-1",
            chain_position="head",
        )
        second = await spawn_subagent_direct(
            task="step two",
            requester_session_key="agent:main:session:chain",
            existing_session_key="agent:main:subagent:existing",
            flow_id="flow-1",
            step_id="step-2",
            chain_id="chain:step-1",
            chain_position="intermediate",
        )
        await asyncio.sleep(0.01)
        return first, second

    first, second = asyncio.run(_go())
    assert first.status == "accepted" and second.status == "accepted"
    runs = find_runs_by_child_session_key("agent:main:subagent:existing")
    assert len(runs) == 2
    assert runs[0].generation == 1 and runs[1].generation == 2
    assert [r.run_id for r in runs] == [first.run_id, second.run_id]
    assert runs[1].step_id == "step-2"
    assert runs[1].chain_id == "chain:step-1"
    assert runs[1].chain_position == "intermediate"


@pytest.mark.asyncio
async def test_build_fork_messages_can_skip_side_chat_marks(monkeypatch):
    from agent import fork as fork_mod
    from agent import state_port

    async def fake_read(_session):
        return [
            HumanMessage(content="parent question"),
            AIMessage(content="parent answer"),
        ]

    monkeypatch.setattr(state_port, "read_messages", fake_read)
    raw = await fork_mod.build_fork_messages("parent", skip_inherited_marks=True)
    marked = await fork_mod.build_fork_messages("parent")
    assert all("side_chat_context" not in m.additional_kwargs for m in raw)
    assert all(m.additional_kwargs.get("side_chat_context") is True for m in marked)
    assert [m.content for m in raw] == ["parent question", "parent answer"]


@pytest.mark.asyncio
async def test_chain_run_forces_json_mode_clears_structured_response_and_forks_history(
    monkeypatch,
):
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    built: list[dict] = []
    cleared: list[dict] = []
    captured_inputs: list[list] = []

    class _Child:
        async def aupdate_state(self, config, values):
            cleared.append({"config": config, "values": values})

        async def ainvoke(self, input, config):
            captured_inputs.append(list(input["messages"]))
            return {
                "messages": [
                    AIMessage(
                        content=json.dumps(
                            {
                                "answer": "ok",
                                "status": "ok",
                                "summary": "done",
                                "details": [],
                                "errors": [],
                                "next_steps": [],
                                "handoff": {},
                            }
                        )
                    )
                ]
            }

    async def fake_build(**kwargs):
        built.append(kwargs)
        return _Child()

    async def fake_fork_messages(parent_key, *, skip_inherited_marks=False):
        assert parent_key == "agent:main:subagent:parent"
        assert skip_inherited_marks is True
        return [HumanMessage(content="PARENT HISTORY")]

    async def fake_prefill(*_args, **_kwargs):
        return None, None

    released: list = []
    finalized: list = []

    async def fake_release(run, child_agent):
        released.append(run.run_id)

    async def fake_finalize(run, outcome, result_text, handoff, judge_result):
        finalized.append((run.run_id, outcome.status, result_text))

    monkeypatch.setattr("agent.fork.build_fork_messages", fake_fork_messages)
    from agent.tools.subagent import model_caps

    monkeypatch.setattr(model_caps, "get_level", lambda *_a: 0)
    seams = spawn_lifecycle.ExecutionSeams(
        execute_subagent=spawn_lifecycle._execute_subagent,
        build_child_agent=fake_build,
        try_ptc_prefill=fake_prefill,
        bind_child_run_context=lambda _run: {},
        run_goal_loop=spawn_lifecycle._run_goal_loop,
        release_child_resources=fake_release,
        finalize_child_run=fake_finalize,
    )
    run = SubagentRunRecord(
        run_id="run-chain",
        child_session_key="agent:main:subagent:chain",
        requester_session_key="agent:main:session:chain",
        task="step task",
        flow_id="flow-1",
        step_id="step-2",
        chain_id="chain:step-1",
        chain_position="intermediate",
        fork_from_session_key="agent:main:subagent:parent",
        generation=2,
        output_schema=schema,
        max_output_tokens=None,
    )
    await spawn_lifecycle._execute_subagent_scoped(
        run,
        "system prompt",
        "[Subagent Task] step task",
        [],
        30.0,
        output_schema=schema,
        goal_max_turns=1,
        seams=seams,
    )
    assert captured_inputs
    assert [m.content for m in captured_inputs[0]] == [
        "PARENT HISTORY",
        "[Mode: EXECUTOR]",
        "[Subagent Task] step task",
    ]
    role_switch, task_message = captured_inputs[0][-2:]
    assert role_switch.metadata == {
        "origin": "internal",
        "internal": True,
        "provenance": "role_switch",
        "run_mode": "executor",
    }
    assert task_message.metadata == {
        "origin": "user",
        "subagent_task": True,
        "task_run_id": "run-chain",
        "task_flow_id": "flow-1",
        "task_step_id": "step-2",
    }
    assert "[Mode:" not in task_message.content
    assert built and built[0]["strategy_level"] == 1
    assert cleared and cleared[0]["values"] == {"structured_response": None}
    assert released == ["run-chain"] and len(finalized) == 1


@pytest.mark.asyncio
async def test_fork_child_uses_snapshot_and_copies_parent_notes(monkeypatch, tmp_path):
    from config import path as config_path
    from agent.tools.plan_notes.path import plan_notes_dir
    from agent.tools.plan_notes.tool import _write

    monkeypatch.setattr(config_path, "APP_HOME", tmp_path)
    parent_key = "agent:main:subagent:parent-notes"
    child_key = "agent:main:subagent:child-notes"
    _write(parent_key, "findings.md", "parent findings")
    assert plan_notes_dir(parent_key).is_dir()

    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    captured_inputs: list[list] = []

    class _Child:
        async def aupdate_state(self, config, values):
            return None

        async def ainvoke(self, input, config):
            captured_inputs.append(list(input["messages"]))
            return {
                "messages": [
                    AIMessage(
                        content=json.dumps(
                            {
                                "answer": "ok",
                                "status": "ok",
                                "summary": "done",
                                "details": [],
                                "errors": [],
                                "next_steps": [],
                                "handoff": {},
                            }
                        )
                    )
                ]
            }

    async def fake_build(**kwargs):
        return _Child()

    async def fake_get_fork_messages(key: str):
        assert key == parent_key
        return [HumanMessage(content="SNAPSHOT HISTORY")]

    async def fake_prefill(*_args, **_kwargs):
        return None, None

    async def fake_release(_run, _child_agent):
        return None

    async def fake_finalize(_run, _outcome, _result_text, _handoff, _judge_result):
        return None

    monkeypatch.setattr(
        "agent.tools.taskflow.tools._fork_snapshot.get_branch_fork_messages",
        fake_get_fork_messages,
    )
    from agent.tools.subagent import model_caps

    monkeypatch.setattr(model_caps, "get_level", lambda *_a: 0)
    seams = spawn_lifecycle.ExecutionSeams(
        execute_subagent=spawn_lifecycle._execute_subagent,
        build_child_agent=fake_build,
        try_ptc_prefill=fake_prefill,
        bind_child_run_context=lambda _run: {},
        run_goal_loop=spawn_lifecycle._run_goal_loop,
        release_child_resources=fake_release,
        finalize_child_run=fake_finalize,
    )
    run = SubagentRunRecord(
        run_id="run-fork-notes",
        child_session_key=child_key,
        requester_session_key="agent:main:session:chain",
        task="step task",
        flow_id="flow-1",
        step_id="step-2",
        chain_id="chain:fork",
        chain_position="head",
        fork_from_session_key=parent_key,
        generation=0,
        output_schema=schema,
        max_output_tokens=None,
    )

    await spawn_lifecycle._execute_subagent_scoped(
        run,
        "system prompt",
        "[Subagent Task] step task",
        [],
        30.0,
        output_schema=schema,
        goal_max_turns=1,
        seams=seams,
    )
    assert [m.content for m in captured_inputs[0]][:3] == [
        "SNAPSHOT HISTORY",
        "[Mode: EXECUTOR]",
        "[Subagent Task] step task",
    ]
    child_note = plan_notes_dir(child_key) / "findings.md"
    parent_note = plan_notes_dir(parent_key) / "findings.md"
    assert child_note.read_text(encoding="utf-8") == "parent findings"
    assert parent_note.read_text(encoding="utf-8") == "parent findings"

    # A fork retry on the same child session must not overwrite its notes.
    child_note.write_text("child edit", encoding="utf-8")
    await spawn_lifecycle._execute_subagent_scoped(
        run,
        "system prompt",
        "[Subagent Task] step task",
        [],
        30.0,
        output_schema=schema,
        goal_max_turns=1,
        seams=seams,
    )
    assert child_note.read_text(encoding="utf-8") == "child edit"
    assert parent_note.read_text(encoding="utf-8") == "parent findings"
