"""Board store CRUD/claim/dependency tests."""

from __future__ import annotations

import pytest

from agent.tools.board import store_sqlite
from agent.tools.board.scope import validate_board_id, validate_task_id
from agent.tools.board.workflow import BoardColumn

pytestmark = [pytest.mark.unit]


def test_create_and_list_roundtrip():
    task = store_sqlite.create_task(
        "default", "Title", "Body", task_id="t1", functional_role="explore", expert_id="e1"
    )
    assert task["column"] == BoardColumn.QUEUED
    assert task["functional_role"] == "explore"
    assert task["expert_id"] == "e1"
    assert store_sqlite.list_tasks("default")[0]["task_id"] == "t1"
    assert store_sqlite.get_task("default", "t1")["title"] == "Title"


def test_dependency_cycle_and_missing_parent_rejected():
    store_sqlite.create_task("default", "A", "", task_id="a")
    with pytest.raises(Exception, match="unknown dependency"):
        store_sqlite.create_task("default", "B", "", task_id="b", depends_on=["missing"])
    store_sqlite.create_task("default", "B", "", task_id="b", depends_on=["a"])
    with pytest.raises(Exception, match="cannot depend on itself"):
        store_sqlite.create_task("default", "S", "", task_id="s", depends_on=["s"])


def test_claim_is_atomic_and_requires_ready():
    store_sqlite.create_task("default", "A", "", task_id="a")
    store_sqlite.create_task("default", "B", "", task_id="b", depends_on=["a"])
    assert store_sqlite.claim_task("default", "a", "o1", 60) is True
    assert store_sqlite.claim_task("default", "a", "o2", 60) is False
    assert store_sqlite.claim_task("default", "b", "o2", 60) is False
    store_sqlite.release_claim("default", "a")
    store_sqlite.mark_task_running("default", "a", "run-a", session_id="child-a")
    store_sqlite.mark_task_done("default", "a", result="ignored-before-done-state")
    assert store_sqlite.claim_task("default", "b", "o2", 60) is True


def test_mark_done_writes_snapshot_and_requeue_clears_run():
    store_sqlite.create_task("default", "A", "", task_id="a")
    assert store_sqlite.claim_task("default", "a", "o", 60)
    store_sqlite.mark_task_running("default", "a", "run-a", session_id="child-a")
    done = store_sqlite.mark_task_done("default", "a", result="the result", handoff={"x": 1})
    assert done["metadata"]["result"] == "the result"
    assert done["metadata"]["handoff"] == {"x": 1}
    store_sqlite.create_task("default", "B", "", task_id="b")
    store_sqlite.mark_task_blocked("default", "b", "boom")
    requeued = store_sqlite.move_task("default", "b", "queued")
    assert requeued["column"] == "queued"
    assert requeued["run_id"] is None and requeued["terminal_reason"] is None


def test_cross_board_isolation_and_id_validation():
    store_sqlite.create_task("one", "A", "", task_id="a")
    store_sqlite.create_task("two", "A", "", task_id="a")
    assert store_sqlite.list_tasks("one")[0]["board_id"] == "one"
    assert store_sqlite.list_tasks("two")[0]["board_id"] == "two"
    with pytest.raises(ValueError):
        validate_board_id("BAD ID")
    with pytest.raises(ValueError):
        validate_task_id("../escape")
    with pytest.raises(ValueError):
        store_sqlite.get_task("", "a")
