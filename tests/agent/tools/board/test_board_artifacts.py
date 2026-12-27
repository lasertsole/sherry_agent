"""Board attachment staging tests."""

from __future__ import annotations

import hashlib
import json

import pytest

from agent.tools.board import artifacts, store_sqlite
from agent.tools.board.tools import board_attach, board_show

pytestmark = [pytest.mark.unit]


def test_board_attach_copies_records_and_updates_metadata(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    src = project / "report.txt"
    src.write_text("hello artifact", encoding="utf-8")
    monkeypatch.setattr("agent.tools.pub_base.path_utils.current_project_dir", lambda _s: project)
    store_sqlite.create_task("default", "T", "", task_id="t1")

    out = json.loads(board_attach.func("default", "t1", ["report.txt"], session_id=""))
    assert out["ok"] is True, out
    assert out["errors"] == []
    item = out["attachments"][0]
    assert item["bytes"] == len(b"hello artifact")
    assert item["sha256"] == hashlib.sha256(b"hello artifact").hexdigest()
    assert item["path"].endswith("/board_attachments/default/t1/report.txt")
    assert (tmp_path / "board_attachments" / "default" / "t1" / "report.txt").is_file()
    assert store_sqlite.get_task("default", "t1")["metadata"]["artifacts"] == [item["path"]]

    shown = json.loads(board_show.func("default", "t1"))
    assert shown["attachments"][0]["name"] == "report.txt"


def test_attach_size_cap_and_bad_path(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    src = project / "big.bin"
    src.write_bytes(b"x" * 32)
    monkeypatch.setattr("agent.tools.pub_base.path_utils.current_project_dir", lambda _s: project)
    monkeypatch.setattr(artifacts, "MAX_ATTACHMENT_BYTES", 10)
    store_sqlite.create_task("default", "T", "", task_id="t1")
    out = json.loads(board_attach.func("default", "t1", ["big.bin", "missing.txt"], session_id=""))
    assert out["ok"] is True
    assert len(out["errors"]) == 2


def test_attach_worker_limited_to_own_task(monkeypatch):
    store_sqlite.create_task("default", "T1", "", task_id="t1")
    store_sqlite.create_task("default", "T2", "", task_id="t2")
    monkeypatch.setattr(
        "agent.tools.board.access.get_run_by_child_session_key",
        lambda _k: type("R", (), {"board_id": "default", "board_task_id": "t1"})(),
    )
    out = json.loads(board_attach.func("default", "t2", ["x.txt"], session_id="child"))
    assert "error" in out and "own board task" in out["error"]
