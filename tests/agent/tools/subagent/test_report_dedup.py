"""Single-JSON child output, handoff extraction, and parent echo de-duplication."""

from __future__ import annotations

import json
import sys
import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage

import agent.tools.subagent.registry.lifecycle as registry_lifecycle
import agent.tools.subagent.spawn.core as spawn_core
from agent.tools.subagent.announce.delivery import _format_result_for_parent
from agent.tools.subagent.spawn.handoff import (
    _extract_handoff_from_agent_result,
    _extract_handoff_json,
    _extract_result_text,
)
from agent.tools.subagent.types.registry import SubagentRunRecord

pytestmark = [pytest.mark.unit]

_BUSINESS_SCHEMA = {
    "type": "object",
    "properties": {"count": {"type": "integer"}},
    "required": ["count"],
    "additionalProperties": False,
}
_HANDOFF = {
    "task_understanding": "counted items",
    "discovered_hard_constraints": ["no network"],
    "locked_decisions": [{"decision": "use index", "reason": "fast"}],
    "failed_branches": [{"branch": "scan", "failure_reason": "slow"}],
    "success_steps": [{"step": "counted", "tool": "terminal", "params": "rg", "outcome": "3"}],
}


def test_result_text_strips_handoff_and_handoff_extractor_keeps_it() -> None:
    payload = {
        "count": 3,
        "status": "completed",
        "summary": "Counted 3",
        "handoff": _HANDOFF,
    }
    agent_result: dict[str, object] = {
        "messages": [AIMessage(content=json.dumps(payload))],
        "structured_response": payload,
    }

    result_text = _extract_result_text(agent_result)
    handoff = _extract_handoff_from_agent_result(agent_result)

    assert json.loads(result_text or "{}") == {
        "count": 3,
        "status": "completed",
        "summary": "Counted 3",
    }
    assert handoff == _HANDOFF
    assert "handoff" not in (result_text or "")


def test_extract_handoff_json_supports_raw_json_and_legacy_fence() -> None:
    raw = json.dumps({"count": 1, "handoff": _HANDOFF})
    assert _extract_handoff_json(raw) == _HANDOFF

    fenced = 'prose\n```json\n{"task_understanding": "legacy"}\n```\n'
    assert _extract_handoff_json(fenced) == {"task_understanding": "legacy"}


class _FakeChildAgent:
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result

    async def ainvoke(self, input: dict, config: dict) -> dict:
        del input, config
        return self.result


async def _run_scoped(
    monkeypatch: pytest.MonkeyPatch,
    *,
    agent_result: dict[str, Any],
    output_schema: dict | None,
) -> tuple[str | None, dict | None]:
    captured: dict[str, Any] = {}

    async def _fake_build(**_: object) -> _FakeChildAgent:
        return _FakeChildAgent(agent_result)

    async def _fake_complete(
        run_id: str,
        outcome,
        result_text,
        expected_generation: int | None = None,
        handoff: dict | None = None,
        judge_verdict: str | None = None,
        judge_feedback: str | None = None,
    ) -> None:
        captured["outcome"] = outcome
        captured["result_text"] = result_text
        captured["handoff"] = handoff

    async def _noop(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(spawn_core, "_build_child_agent", _fake_build)
    monkeypatch.setattr(registry_lifecycle, "complete_subagent_run", _fake_complete)
    monkeypatch.setattr(spawn_core, "fire_progress_hook", _noop)
    monkeypatch.setattr(spawn_core, "fire_ended_hook", _noop)
    pub_func = sys.modules.get("pub.func")
    if pub_func is not None:
        monkeypatch.setattr(pub_func, "build_agent_config", lambda **_: {}, raising=False)

    run = SubagentRunRecord(
        run_id=uuid.uuid4().hex[:12],
        child_session_key=f"agent:main:subagent:{uuid.uuid4().hex[:12]}",
        requester_session_key="agent:main:session:test",
        task="count items",
        spawned_by="agent:main:session:test",
    )
    await spawn_core._execute_subagent(
        run=run,
        system_prompt="sys",
        user_message="count items",
        tools=[],
        timeout_seconds=0.0,
        output_schema=output_schema,
        goal_max_turns=1,
    )
    return captured.get("result_text"), captured.get("handoff")


@pytest.mark.asyncio
async def test_schema_step_stores_business_json_and_handoff_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "count": 3,
        "status": "completed",
        "summary": "Counted 3",
        "details": ["ran a count"],
        "handoff": _HANDOFF,
    }
    result_text, handoff = await _run_scoped(
        monkeypatch,
        agent_result={"messages": [AIMessage(content="")], "structured_response": payload},
        output_schema=_BUSINESS_SCHEMA,
    )

    # Injected wrapper fields and handoff are stripped: stored JSON matches
    # the ORIGINAL additionalProperties:false business schema.
    assert json.loads(result_text or "{}") == {"count": 3}
    assert handoff == _HANDOFF


@pytest.mark.asyncio
async def test_schemaless_step_keeps_result_fields_but_strips_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "status": "completed",
        "summary": "Counted 3",
        "details": ["ran a count"],
        "handoff": _HANDOFF,
    }
    result_text, handoff = await _run_scoped(
        monkeypatch,
        agent_result={"messages": [AIMessage(content="")], "structured_response": payload},
        output_schema=None,
    )

    stored = json.loads(result_text or "{}")
    assert stored["status"] == "completed"
    assert stored["summary"] == "Counted 3"
    assert "handoff" not in stored
    assert handoff == _HANDOFF


def test_parent_echo_uses_summary_not_the_whole_json() -> None:
    payload = json.dumps(
        {
            "status": "completed",
            "summary": "Implemented the parser",
            "details": ["edited parser.py", "tests pass"],
            "handoff": _HANDOFF,
        }
    )

    rendered = _format_result_for_parent(payload, 2000)

    assert "Status: completed" in rendered
    assert "Summary: Implemented the parser" in rendered
    assert "Key actions: edited parser.py; tests pass" in rendered
    assert "handoff" not in rendered


def test_parent_echo_keeps_plain_legacy_text() -> None:
    assert _format_result_for_parent("done", 100) == "done"
