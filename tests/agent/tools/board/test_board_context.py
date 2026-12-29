"""Board worker context tests."""

from __future__ import annotations


import pytest

from agent.tools.board import context, store_sqlite

pytestmark = [pytest.mark.unit]


def _make_parent_done(task_id: str, result: str, handoff: dict | None = None) -> None:
    store_sqlite.create_task("default", task_id, "parent body", task_id=task_id)
    store_sqlite.mark_task_blocked("default", task_id, "seed") if False else None
    store_sqlite.claim_task("default", task_id, "o", 60)
    store_sqlite.mark_task_running("default", task_id, f"run-{task_id}", session_id=f"s-{task_id}")
    store_sqlite.mark_task_done("default", task_id, result=result, handoff=handoff)


def test_context_sections_parent_comments_attachments_and_idempotence():
    _make_parent_done("p1", "parent result", {"task_understanding": "u"})
    store_sqlite.create_task("default", "Child", "child body", task_id="c1", depends_on=["p1"])
    store_sqlite.add_task_comment("default", "c1", "alice", "handoff note")
    store_sqlite.upsert_task_attachment("default", "c1", "a.txt", "/tmp/a.txt", 3, "abc")

    ctx = context.build_board_worker_context("default", "c1")
    assert "## Board Task" in ctx
    assert "## Attachments" in ctx and "a.txt" in ctx
    assert "## Parent task results" in ctx and "parent result" in ctx
    assert "task_understanding" in ctx
    assert "## Comments" in ctx and "alice" in ctx and "handoff note" in ctx
    assert "## Board Coordination" in ctx
    assert "Flow context" not in ctx

    composed = context.compose_board_task_prompt("default", "c1", "child body")
    assert composed.startswith("child body\n\n<!-- sherry:board-context:default:c1 -->")
    assert context.compose_board_task_prompt("default", "c1", composed) == composed


def test_context_skips_non_done_parent_and_handles_missing_task():
    store_sqlite.create_task("default", "Parent", "", task_id="p1")
    store_sqlite.create_task("default", "Child", "", task_id="c1", depends_on=["p1"])
    ctx = context.build_board_worker_context("default", "c1")
    assert "## Parent task results" not in ctx
    assert context.build_board_worker_context("default", "missing") == ""
    assert context.compose_board_task_prompt("default", "missing", "body") == "body"


def test_context_fails_open_when_store_errors(monkeypatch):
    store_sqlite.create_task("default", "A", "", task_id="a")
    monkeypatch.setattr(
        store_sqlite, "get_task", lambda *a: (_ for _ in ()).throw(RuntimeError("x"))
    )
    assert context.build_board_worker_context("default", "a") == ""


def test_parent_result_falls_back_to_run_record(monkeypatch):
    store_sqlite.create_task("default", "Parent", "", task_id="p1")
    store_sqlite.claim_task("default", "p1", "o", 60)
    store_sqlite.mark_task_running("default", "p1", "run-p", session_id="sp")
    # Simulate a done parent row whose metadata snapshot is absent (legacy row).
    store_sqlite.mark_task_done("default", "p1")
    store_sqlite.create_task("default", "Child", "", task_id="c1", depends_on=["p1"])
    from agent.tools.subagent.types.registry import (
        CompletionState,
        ExecutionState,
        ExecutionStatus,
        RunOutcome,
        RunOutcomeStatus,
        SubagentRunRecord,
    )

    run = SubagentRunRecord(
        run_id="run-p",
        child_session_key="sp",
        requester_session_key="req",
        task="t",
        execution=ExecutionState(
            status=ExecutionStatus.TERMINAL,
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
        ),
        completion=CompletionState(required=True, result_text="from run record"),
    )
    monkeypatch.setattr(
        "agent.tools.subagent.registry.get_run",
        lambda run_id: run if run_id == "run-p" else None,
    )
    assert "from run record" in context.build_board_worker_context("default", "c1")
