"""Board caller access tests."""

from __future__ import annotations

import pytest

from agent.tools.board import access, store_sqlite

pytestmark = [pytest.mark.unit]


def test_resolve_caller_from_run_board_fields(monkeypatch):
    run = type(
        "R",
        (),
        {"board_id": "alpha", "board_task_id": "t1"},
    )()
    monkeypatch.setattr(access, "resolve_caller_session_key", lambda _s: "agent:main:subagent:x")
    monkeypatch.setattr(access, "get_run_by_child_session_key", lambda _k: run)
    caller = access.resolve_board_caller("child")
    assert caller.board_id == "alpha" and caller.task_id == "t1"
    assert "x" in access.caller_author(caller)


def test_cross_board_and_owned_task_checks(monkeypatch):
    store_sqlite.create_task("alpha", "A", "", task_id="t1")
    store_sqlite.create_task("alpha", "B", "", task_id="t2")
    monkeypatch.setattr(access, "resolve_caller_session_key", lambda _s: "agent:main:subagent:x")
    monkeypatch.setattr(
        access,
        "get_run_by_child_session_key",
        lambda _k: type("R", (), {"board_id": "alpha", "board_task_id": "t1"})(),
    )
    caller = access.resolve_board_caller("child")
    assert access.ensure_board_access(caller, "alpha", "t1") is None
    assert "cross-board" in (access.ensure_board_access(caller, "beta", "t1") or "")
    assert "own board task" in (
        access.ensure_board_access(caller, "alpha", "t2", require_owned_task=True) or ""
    )
    main = access.BoardCaller(session_key="main", board_id=None, task_id=None)
    assert access.ensure_board_access(main, "alpha", "t2") is None
    assert "invalid board_id" in (access.ensure_board_access(main, "Bad", "t1") or "")
