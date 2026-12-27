"""Board <-> spawn request/record binding tests."""

from __future__ import annotations

import pytest

from agent.tools.subagent.spawn.request import SpawnRequest
from agent.tools.subagent.types.registry import SubagentRunRecord

pytestmark = [pytest.mark.unit]


def test_spawn_request_accepts_board_fields():
    req = SpawnRequest.from_legacy(
        task="t",
        requester_session_key="agent:main:session:x",
        board_id="alpha",
        board_task_id="t1",
    )
    assert req.board_id == "alpha" and req.board_task_id == "t1"


def test_old_run_record_without_board_fields_deserializes():
    old = SubagentRunRecord(
        run_id="r1",
        child_session_key="agent:main:subagent:r1",
        requester_session_key="agent:main:session:x",
        task="t",
    ).model_dump_json()
    import json

    payload = json.loads(old)
    payload.pop("board_id", None)
    payload.pop("board_task_id", None)
    restored = SubagentRunRecord.model_validate_json(json.dumps(payload))
    assert restored.board_id is None and restored.board_task_id is None


def test_board_binding_prefers_explicit_then_inherits_requester(monkeypatch):
    from agent.tools.subagent.spawn.board_binding import resolve_board_binding

    requester_run = type("R", (), {"board_id": "parent-board", "board_task_id": "parent-task"})()
    monkeypatch.setattr(
        "agent.tools.subagent.registry.get_run_by_child_session_key",
        lambda _key: requester_run,
    )
    inherited = SpawnRequest.from_legacy(task="t", requester_session_key="req")
    assert resolve_board_binding(inherited, "req") == ("parent-board", "parent-task")
    explicit = SpawnRequest.from_legacy(
        task="t",
        requester_session_key="req",
        board_id="board",
        board_task_id="task",
    )
    assert resolve_board_binding(explicit, "req") == ("board", "task")
