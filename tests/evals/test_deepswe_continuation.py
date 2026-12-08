"""The eval driver's plan-continuation reader (the server owns the real trigger)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from evals.deepswe import suite

pytestmark = [pytest.mark.unit, pytest.mark.timeout(30)]


def test_open_plan_items_reads_open_todos_and_flows(tmp_path: Path):
    stores = tmp_path / "stores"
    stores.mkdir()
    with sqlite3.connect(stores / "registry.db") as connection:
        connection.execute(
            "CREATE TABLE todos (session_id TEXT, todo_id INTEGER NOT NULL, "
            "content TEXT, status TEXT, PRIMARY KEY (session_id, todo_id))"
        )
        connection.execute(
            "CREATE TABLE task_flows (session_id TEXT, flow_id TEXT PRIMARY KEY, status TEXT)"
        )
        connection.execute("INSERT INTO todos VALUES ('sess-a', 1, 'finished item', 'completed')")
        connection.execute("INSERT INTO todos VALUES ('sess-a', 2, 'verify item', 'in_progress')")
        connection.execute("INSERT INTO todos VALUES ('sess-a', 3, 'skipped item', 'cancelled')")
        connection.execute("INSERT INTO task_flows VALUES ('sess-a', 'flow-open', 'running')")
        connection.execute("INSERT INTO task_flows VALUES ('sess-a', 'flow-done', 'done')")
        connection.commit()

    items = suite._open_plan_items(tmp_path, "sess-a")

    assert any("verify item" in item and "in_progress" in item for item in items)
    assert any("flow-open" in item for item in items)
    assert not any("finished item" in item for item in items)
    assert not any("flow-done" in item for item in items)


def test_open_plan_items_is_scoped_to_one_session(tmp_path: Path):
    """The registry is run-wide: another task's open plan must not leak in."""
    stores = tmp_path / "stores"
    stores.mkdir()
    with sqlite3.connect(stores / "registry.db") as connection:
        connection.execute(
            "CREATE TABLE todos (session_id TEXT, todo_id INTEGER NOT NULL, "
            "content TEXT, status TEXT, PRIMARY KEY (session_id, todo_id))"
        )
        connection.execute(
            "CREATE TABLE task_flows (session_id TEXT, flow_id TEXT PRIMARY KEY, status TEXT)"
        )
        # A previous task left its plan open...
        connection.execute(
            "INSERT INTO todos VALUES ('sess-prev', 1, 'previous task item', 'pending')"
        )
        connection.execute("INSERT INTO task_flows VALUES ('sess-prev', 'prev-flow', 'running')")
        # ...while this task finished everything.
        connection.execute("INSERT INTO todos VALUES ('sess-now', 1, 'my item', 'completed')")
        connection.execute("INSERT INTO task_flows VALUES ('sess-now', 'my-flow', 'done')")
        connection.commit()

    assert suite._open_plan_items(tmp_path, "sess-now") == []

    previous = suite._open_plan_items(tmp_path, "sess-prev")
    assert any("previous task item" in item for item in previous)
    assert not any("my item" in item for item in previous)


def test_flow_in_flight_is_scoped_to_one_session(tmp_path: Path):
    stores = tmp_path / "stores"
    stores.mkdir()
    dispatched = '{"steps": [{"step_id": "s1", "status": "dispatched"}]}'
    with sqlite3.connect(stores / "registry.db") as connection:
        connection.execute(
            "CREATE TABLE task_flows (session_id TEXT, flow_id TEXT PRIMARY KEY, "
            "status TEXT, state_json TEXT)"
        )
        connection.execute(
            "INSERT INTO task_flows VALUES ('sess-now', 'my-flow', 'running', ?)",
            ('{"steps": [{"step_id": "s1", "status": "done"}]}',),
        )
        connection.execute(
            "INSERT INTO task_flows VALUES ('sess-prev', 'prev-flow', 'running', ?)",
            (dispatched,),
        )
        connection.commit()

    assert suite._flow_in_flight(tmp_path, "sess-now") is False
    assert suite._flow_in_flight(tmp_path, "sess-prev") is True


def test_open_plan_items_without_a_registry_is_empty(tmp_path: Path):
    assert suite._open_plan_items(tmp_path, "sess-a") == []


def test_open_plan_items_prefers_the_sandbox_registry(tmp_path: Path):
    sandbox_stores = tmp_path / "sandbox" / "stores"
    sandbox_stores.mkdir(parents=True)
    with sqlite3.connect(sandbox_stores / "registry.db") as connection:
        connection.execute(
            "CREATE TABLE todos (session_id TEXT, todo_id INTEGER NOT NULL, "
            "content TEXT, status TEXT, PRIMARY KEY (session_id, todo_id))"
        )
        connection.execute(
            "CREATE TABLE task_flows (session_id TEXT, flow_id TEXT PRIMARY KEY, status TEXT)"
        )
        connection.execute("INSERT INTO todos VALUES ('sess-a', 1, 'sandbox item', 'pending')")
        connection.commit()

    items = suite._open_plan_items(tmp_path, "sess-a")

    assert any("sandbox item" in item for item in items)


def test_acceptance_checklist_extracts_the_normative_clauses():
    instruction = (
        "httpx responses cannot currently stream JSON values.\n"
        "Add Response.iter_json(). These must raise httpx.DecodingError unless "
        "the Content-Type is application/json. Media type matching is "
        "case-insensitive. The +json suffix applies only to application/ types.\n"
    )

    items = suite._acceptance_checklist(instruction)

    joined = " ".join(items)
    assert "must raise" in joined
    assert "case-insensitive" in joined
    assert "only" in joined
    assert all(len(item) >= 20 for item in items)
    assert len(items) <= 8


def test_a_reviewer_spawn_gets_the_checklist_exactly_once(monkeypatch):
    from evals import external_bench

    monkeypatch.setattr(
        external_bench, "_REVIEWER_CHECKLIST", ("item one", "item two"), raising=False
    )
    args = {"task": "verify the change", "functional_role": "reviewer"}

    assert external_bench._augment_reviewer_task(args) is True
    assert "ACCEPTANCE CHECKLIST" in args["task"]
    assert "item one" in args["task"] and "item two" in args["task"]
    assert external_bench._augment_reviewer_task(args) is False


def test_the_task_work_root_stays_outside_the_product_checkout(monkeypatch):
    results = suite.REPO_ROOT / "evals" / "results" / "deepswe" / "run-x"

    default_root = suite._work_root(results)
    assert not str(default_root).startswith(str(suite.REPO_ROOT))

    monkeypatch.setenv("SHERRY_EVAL_WORK_ROOT", str(suite.REPO_ROOT / "_outside"))
    overridden = suite._work_root(results)
    assert overridden == suite.REPO_ROOT / "_outside" / "run-x"


def test_path_denial_markers_cover_the_three_guards():
    from evals import external_bench

    assert external_bench._is_path_denial('{"error": "External file access denied: C:/x"}')
    assert external_bench._is_path_denial(
        "Sherry self-file access denied: /repo/evals/results/x/workspace/httpx/_a.py"
    )
    assert external_bench._is_path_denial("PathGuard: rejected terminal(commands='cd /app')")
    assert not external_bench._is_path_denial("all tests passed")
    assert not external_bench._is_path_denial("")


@pytest.mark.asyncio
async def test_run_task_clears_session_timer_on_setup_failure(tmp_path, monkeypatch):
    """An aborted task must not leave the heartbeat timer firing forever."""
    from evals import external_bench
    from runtime import timer_call_register

    cleared: list[str] = []

    def _boom(*args, **kwargs):
        raise RuntimeError("extract failed on purpose")

    monkeypatch.setattr(external_bench, "extract_workdir", _boom)
    monkeypatch.setattr(timer_call_register, "clear_session", cleared.append)

    from evals.deepswe.instances import Task

    task = Task(
        task_id="timer-leak-demo",
        task_dir=tmp_path,
        repo="example/repo",
        base_commit="a" * 40,
        language="typescript",
        image="task:tag",
        verifier_timeout_s=1.0,
        verifier_network="none",
        build_timeout_s=1.0,
        instruction="Fix the bug.",
    )
    result, _payload = await suite._run_task(
        task,
        "verifier:tag",
        tmp_path,
        timeout=1.0,
        keep_workdirs=True,
        gold_checked=False,
    )

    assert result["failure_kind"] == "harness"
    assert len(cleared) == 1
    assert cleared[0].startswith("evals-deepswe-timer-leak-demo-")
