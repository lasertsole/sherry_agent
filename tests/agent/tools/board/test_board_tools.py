"""Board tool behavior tests."""

from __future__ import annotations

import json

import pytest

from agent.tools.board import store_sqlite
from agent.tools.board.tools import (
    board_comment,
    board_create,
    board_list,
    board_move,
    board_show,
)

pytestmark = [pytest.mark.unit]


def _payload(raw: str) -> dict:
    return json.loads(raw)


def test_create_list_show_comment_and_move():
    created = _payload(board_create.func("default", "Title", "Body", task_id="t1"))
    assert created["ok"] is True
    assert created["task"]["task_id"] == "t1"

    listed = _payload(board_list.func("default"))
    assert [t["task_id"] for t in listed["tasks"]] == ["t1"]

    shown = _payload(board_show.func("default", "t1"))
    assert shown["task"]["title"] == "Title"

    commented = _payload(board_comment.func("default", "t1", "note", "alice"))
    assert commented["ok"] is True
    row = store_sqlite.get_task("default", "t1")
    assert row["column"] == "queued"
    shown = _payload(board_show.func("default", "t1"))
    assert shown["comments"][-1]["body"] == "note"

    # fake blocked state to test manual requeue
    store_sqlite.mark_task_blocked("default", "t1", "x")
    moved = _payload(board_move.func("default", "t1", "queued"))
    assert moved["task"]["column"] == "queued"


def test_comment_cross_board_denied_and_truncated(monkeypatch):
    store_sqlite.create_task("alpha", "A", "", task_id="t1")
    store_sqlite.create_task("beta", "B", "", task_id="t1")
    monkeypatch.setattr(
        "agent.tools.board.access.resolve_caller_session_key",
        lambda _s: "agent:main:subagent:x",
    )
    monkeypatch.setattr(
        "agent.tools.board.access.get_run_by_child_session_key",
        lambda _k: type("R", (), {"board_id": "alpha", "board_task_id": "t1"})(),
    )
    assert "cross-board" in board_comment.func("beta", "t1", "nope", session_id="child")
    long_text = "x" * 3000
    out = _payload(board_comment.func("alpha", "t1", long_text, session_id="child"))
    assert out["ok"] is True and out["truncated"] is True
    assert len(store_sqlite.list_task_comments("alpha", "t1")[-1]["body"]) == 2000


def test_tool_metadata_contracts():
    assert board_show.metadata["concurrent_safe"] is True
    assert board_comment.metadata["concurrent_safe"] is False
    assert board_comment.metadata["scope"] == "both"
