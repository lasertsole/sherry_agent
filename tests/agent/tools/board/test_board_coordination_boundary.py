"""Board comments stay separate from project coordination storage."""

from __future__ import annotations

import json

import pytest

from agent.tools.board import store_sqlite
from agent.tools.board.tools import board_comment
from agent.tools.pub_base.coordination import coordination_db_path

pytestmark = [pytest.mark.unit]


def test_board_comment_does_not_touch_coordination_db(tmp_path):
    store_sqlite.create_task("default", "T", "", task_id="t1")
    before = store_sqlite.get_task("default", "t1")
    raw = board_comment.func("default", "t1", "cross-card handoff", "alice")
    out = json.loads(raw)
    assert out["ok"] is True and out["event_id"] >= 1
    after = store_sqlite.get_task("default", "t1")
    assert after["column"] == before["column"]
    assert after["updated_at"] == before["updated_at"]
    assert not coordination_db_path(tmp_path).exists()
    comments = store_sqlite.list_task_comments("default", "t1")
    assert comments[-1]["body"] == "cross-card handoff"
