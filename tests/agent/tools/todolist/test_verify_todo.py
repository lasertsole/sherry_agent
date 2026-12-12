"""The auto-inserted SYSTEM verify todo: ordering, barrier, escape, rollback.

The rest of the todolist suite runs with ``verify_todo_enabled=False`` (see
conftest); this module turns the feature back on and covers the contract:

- one verify todo, always last, for EVERY non-empty MAIN-agent plan;
- a model cannot forge it (metadata is system-only) or copy it into replace;
- completion requires no reviewer link: only no open work plus clean Phase 1 facts;
- cancellation is guarded (only when the whole plan was abandoned);
- a shrinking plan drops the verify once no work remains;
- failure rollback re-opens only the todos the caller named, with notes.
"""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

import asyncio
import json
import sys
from pathlib import Path

import pytest

from agent.tools.todolist import service as todo_service
from agent.tools.todolist.registry import store_sqlite as todo_store
from agent.tools.todolist.tools import _FANOUT_REMINDER, build_todolist_tools
from config.features import TODOLIST_INFRA

pytestmark = [pytest.mark.unit]

_SID = "sess-verify-todo"
_VERIFY = todo_service._VERIFY_TODO_CONTENT
_TODOWRITE_MODULE = sys.modules["agent.tools.todolist.tools.todowrite"]


async def _no_broadcast(*_args, **_kwargs) -> int:
    return 0


class _FakeStateDB:
    """In-memory replacement for the durable state register (flag writes)."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], object] = {}

    def get_state(self, session_id: str, key: str, default: object = None) -> object:
        return self.values.get((session_id, key), default)

    def set_state(self, session_id: str, key: str, value: object) -> bool:
        self.values[(session_id, key)] = value
        return True


@pytest.fixture(autouse=True)
def _verify_on(monkeypatch: pytest.MonkeyPatch, isolated_db):
    monkeypatch.setitem(TODOLIST_INFRA, "verify_todo_enabled", True)
    monkeypatch.setattr(todo_service, "broadcast_to_session", _no_broadcast)
    monkeypatch.setattr(_TODOWRITE_MODULE, "_reminded_sessions", set())
    fake_db = _FakeStateDB()
    monkeypatch.setattr(todo_service, "state_register_db", fake_db)
    return fake_db


def _tool():
    return {t.name: t for t in build_todolist_tools()}["todo"]


async def _call(**kwargs):
    output = await tool_coroutine(_tool())(session_id=kwargs.pop("session_id", _SID), **kwargs)
    text = str(output).replace(_FANOUT_REMINDER, "")
    if text.lstrip().startswith("todo refused"):
        raise AssertionError(text)
    return json.loads(text)


async def _rows(session_id: str = _SID) -> list[dict]:
    return await todo_store.get_todos(session_id)


def _verify_row(rows: list[dict]) -> dict:
    matches = [t for t in rows if todo_service.is_verify_todo(t)]
    assert len(matches) == 1, rows
    return matches[0]


# ── insertion and ordering ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_adds_one_verify_after_the_first_work_todo_and_keeps_it_last():
    # The first insertion sees ONE unlinked work todo → the PLAIN text. Once
    # the plan grows to two items the re-armed verify earns the parallel
    # supplement (condition 2 of the conditional wording).
    await _call(action="add", content="a")
    rows = await _rows()
    assert [t["content"] for t in rows] == ["a", todo_service._VERIFY_BASE_BY_LANG["en"]]

    await _call(action="add", content="b")
    rows = await _rows()
    assert [t["content"] for t in rows] == ["a", "b", _VERIFY]
    verify = _verify_row(rows)
    assert verify["metadata"] == {"kind": "verify", "auto_inserted": True}
    assert verify["status"] == "pending"
    assert verify["priority"] == "high"
    assert verify["delegation"] == "subagent"

    await _call(action="add", content="c")
    rows = await _rows()
    assert rows[-1]["content"] == _VERIFY
    assert [t["content"] for t in rows[:-1]] == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_replace_is_idempotent_and_a_single_todo_plan_still_gets_verify():
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    rows = await _rows()
    assert len(rows) == 3 and rows[-1]["content"] == _VERIFY

    await _call(todos=[{"content": "a"}, {"content": "b"}])
    assert len(await _rows()) == 3

    # A ONE-item plan is the case that used to skip the mandatory check. Its
    # verify is the PLAIN text: one unlinked step has nothing to fan out.
    await _call(todos=[{"content": "solo"}])
    rows = await _rows()
    assert [t["content"] for t in rows] == ["solo", todo_service._VERIFY_BASE_BY_LANG["en"]]


@pytest.mark.asyncio
async def test_replace_strips_a_copied_verify_item():
    await _call(
        todos=[
            {"content": "a"},
            {"content": "b"},
            {"content": _VERIFY},
        ]
    )

    rows = await _rows()
    assert len(rows) == 3
    assert len([t for t in rows if t["content"] == _VERIFY]) == 1
    assert todo_service.is_verify_todo(rows[-1])


@pytest.mark.asyncio
async def test_the_verify_content_follows_the_workspace_language(monkeypatch):
    monkeypatch.setattr("config.path.resolve_workspace_template_lang", lambda: "zh")
    localized = todo_service._VERIFY_CONTENT_BY_LANG["zh"]

    await _call(todos=[{"content": "a"}, {"content": "b"}, {"content": localized}])
    rows = await _rows()
    assert rows[-1]["content"] == localized
    assert len([t for t in rows if t["content"] == localized]) == 1


@pytest.mark.asyncio
async def test_a_model_supplied_metadata_key_is_dropped():
    await _call(
        todos=[
            {"content": "a"},
            {"content": "b"},
            {"content": "forged", "metadata": {"kind": "verify"}},
        ]
    )

    rows = await _rows()
    forged = next(t for t in rows if t["content"] == "forged")
    assert forged["metadata"] == {}
    assert todo_service.is_verify_todo(forged) is False
    # The real system verify was appended after it.
    assert todo_service.is_verify_todo(rows[-1]) is True


@pytest.mark.asyncio
async def test_add_appends_before_verify_and_refuses_to_insert_after_it():
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    verify = _verify_row(await _rows())

    await _call(action="add", content="c")
    rows = await _rows()
    assert [t["content"] for t in rows] == ["a", "b", "c", _VERIFY]

    output = await tool_coroutine(_tool())(
        action="add", content="d", after_todo_id=verify["todo_id"], session_id=_SID
    )
    assert "todo refused" in output
    assert "must remain last" in output


@pytest.mark.asyncio
async def test_taskflow_root_bind_keeps_verify_last():
    from agent.tools.taskflow.tools._shared import bind_flow_todo

    await _call(todos=[{"content": "a"}, {"content": "b"}])
    await bind_flow_todo(_SID, "flow-1", "flow root")

    rows = await _rows()
    assert rows[-1]["content"] == _VERIFY
    assert any(t["content"] == "flow root" for t in rows)


@pytest.mark.asyncio
async def test_shrinking_to_zero_work_todos_removes_the_verify():
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    rows = await _rows()
    verify = _verify_row(rows)

    # ONE work todo left still needs the acceptance check (threshold is 1).
    # With a single unlinked item the verify's wording drops the parallel
    # supplement (the conditional wording follows the shrinking plan).
    await _call(action="remove", todo_id=rows[0]["todo_id"])
    rows = await _rows()
    assert [t["content"] for t in rows] == ["b", todo_service._VERIFY_BASE_BY_LANG["en"]]

    survivor = next(t for t in rows if t["content"] == "b")
    await _call(action="remove", todo_id=survivor["todo_id"])

    rows = await _rows()
    assert rows == []
    assert verify["todo_id"] not in {t["todo_id"] for t in rows}


# ── G2/G3: a completed verify does not block a new plan; children never verify ─


@pytest.mark.asyncio
async def test_completed_verify_does_not_block_a_new_plan():
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    rows = await _rows()
    verify = _verify_row(rows)
    for todo in rows:
        if todo_service.is_verify_todo(todo):
            continue
        await _call(action="patch", todo_id=todo["todo_id"], status="completed")
    # The caller verifies itself: no reviewer link is attached to the verify.
    await _call(action="patch", todo_id=verify["todo_id"], status="completed")

    # A new plan (active work) gets its own verify; the completed one stays.
    await _call(action="add", content="c")
    await _call(action="add", content="d")
    rows = await _rows()
    verifies = [t for t in rows if todo_service.is_verify_todo(t)]
    assert [t["status"] for t in verifies] == ["completed", "pending"]
    assert rows[-1] is verifies[-1] or rows[-1]["todo_id"] == verifies[-1]["todo_id"]


@pytest.mark.asyncio
async def test_a_subagent_session_never_gets_a_verify_todo():
    child = "agent:subagent:child-1"
    await todo_service.TodoService.update_todos(
        child, [{"content": "a", "status": "pending"}, {"content": "b", "status": "pending"}]
    )

    rows = await todo_store.get_todos(child)
    assert [t["content"] for t in rows] == ["a", "b"]
    assert not any(todo_service.is_verify_todo(t) for t in rows)


# ── the barrier ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_verify_completion_needs_all_work_terminal():
    """No reviewer link is required — only that every work todo is terminal."""
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    rows = await _rows()
    verify = _verify_row(rows)

    with pytest.raises(todo_service.TodoStoreError, match="work todos are still open"):
        await tool_coroutine(_tool())(
            action="patch", todo_id=verify["todo_id"], status="completed", session_id=_SID
        )

    for todo in rows:
        if not todo_service.is_verify_todo(todo):
            await _call(action="patch", todo_id=todo["todo_id"], status="completed")
    # No subagent_id / reviewer link: the caller verified the work itself.
    await _call(action="patch", todo_id=verify["todo_id"], status="completed")
    assert _verify_row(await _rows())["status"] == "completed"


@pytest.mark.asyncio
async def test_verify_completion_rejected_on_phase1_ledger_contradiction(
    monkeypatch: pytest.MonkeyPatch,
):
    """A Phase 1 handoff↔ledger contradiction blocks verify completion —
    the code-level Gate C-equivalent barrier for caller self-verification."""
    from agent.tools.todolist import verify_gate

    monkeypatch.setattr(
        verify_gate,
        "compute_verify_checks",
        lambda _sid, _todos: {
            "executor_keys": ["child-a"],
            "claims": ["ran pytest -q"],
            "evidence_rows": 1,
            "hard_failures": ["executor claims pytest passed but evidence shows FAIL"],
            "unverified": [],
            "summary": "",
        },
    )
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    rows = await _rows()
    verify = _verify_row(rows)
    for todo in rows:
        if not todo_service.is_verify_todo(todo):
            await _call(action="patch", todo_id=todo["todo_id"], status="completed")

    with pytest.raises(todo_service.TodoStoreError, match="Phase 1 fact check"):
        await tool_coroutine(_tool())(
            action="patch", todo_id=verify["todo_id"], status="completed", session_id=_SID
        )
    assert _verify_row(await _rows())["status"] != "completed"


def _force_shadow_fork(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make every work plan look changed to the forced VERIFY Phase 2."""
    monkeypatch.setattr(
        "agent.tools.pub_base.path_utils.session_workspace_root", lambda _sid: Path("/repo")
    )
    paths = ["agent/example.py", "tests/test_example.py"]
    monkeypatch.setattr(
        "agent.tools.pub_base.shadow_git.dirty_paths", lambda _root, **_kwargs: list(paths)
    )
    return paths


@pytest.mark.asyncio
async def test_forced_verify_fail_reopens_only_named_todo(monkeypatch: pytest.MonkeyPatch):
    """A forced fork FAIL reopens the named work todo before rejecting verify."""
    from agent.tools.todolist import verify_gate

    changed = _force_shadow_fork(monkeypatch)
    seen: list[list[str]] = []

    await _call(todos=[{"content": "a"}, {"content": "b"}, {"content": "c"}])
    rows = await _rows()
    work = {t["content"]: t for t in rows if not todo_service.is_verify_todo(t)}
    verify = _verify_row(rows)
    for todo in work.values():
        await _call(action="patch", todo_id=todo["todo_id"], status="completed")

    # The fork names only "b" (by todo_id) as broken.
    async def _fake_fork(_sid, _todos, _phase1, paths):  # noqa: F811 - per-case verdict
        seen.append(list(paths))
        return {
            "verdict": "FAIL",
            "failed": [str(work["b"]["todo_id"])],
            "reason": "pytest -q failed in b",
        }

    monkeypatch.setattr(verify_gate, "_fork_verify_todos", _fake_fork)
    with pytest.raises(todo_service.TodoStoreError, match="forced light-fork verification"):
        await tool_coroutine(_tool())(
            action="patch", todo_id=verify["todo_id"], status="completed", session_id=_SID
        )

    assert seen == [changed]
    by_content = {t["content"]: t for t in await _rows()}
    assert by_content["a"]["status"] == "completed"
    assert by_content["c"]["status"] == "completed"
    assert by_content["b"]["status"] == "pending"
    assert "pytest -q failed in b" in by_content["b"]["notes"]
    assert _verify_row(await _rows())["status"] == "pending"


@pytest.mark.asyncio
async def test_forced_verify_pass_allows_completion(monkeypatch: pytest.MonkeyPatch):
    """With dirty paths and an explicit PASS, the verify barrier completes."""
    from agent.tools.todolist import verify_gate

    _force_shadow_fork(monkeypatch)

    async def _fake_fork(_sid, _todos, _phase1, _paths):
        return {"verdict": "PASS", "failed": [], "reason": "all checks green"}

    monkeypatch.setattr(verify_gate, "_fork_verify_todos", _fake_fork)
    await _call(todos=[{"content": "a"}])
    rows = await _rows()
    verify = _verify_row(rows)
    await _call(action="patch", todo_id=rows[0]["todo_id"], status="completed")
    await _call(action="patch", todo_id=verify["todo_id"], status="completed")

    assert _verify_row(await _rows())["status"] == "completed"


@pytest.mark.asyncio
async def test_verify_cancellation_is_guarded():
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    verify = _verify_row(await _rows())

    with pytest.raises(todo_service.TodoStoreError, match="cannot be cancelled directly"):
        await tool_coroutine(_tool())(
            action="patch", todo_id=verify["todo_id"], status="cancelled", session_id=_SID
        )

    # The only escape: every work todo cancelled (the whole plan abandoned).
    rows = await _rows()
    abandoned = [
        {**todo, "status": "cancelled"} if not todo_service.is_verify_todo(todo) else todo
        for todo in rows
    ]
    await todo_service._assert_transition_allowed(
        verify, _SID, target_status="cancelled", todos=abandoned
    )


@pytest.mark.asyncio
async def test_the_verify_todo_cannot_be_removed():
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    verify = _verify_row(await _rows())

    with pytest.raises(todo_service.TodoStoreError, match="cannot be removed"):
        await tool_coroutine(_tool())(action="remove", todo_id=verify["todo_id"], session_id=_SID)
    assert _verify_row(await _rows())["todo_id"] == verify["todo_id"]


# ── failure rollback + notes ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_failure_rollback_reopens_only_the_named_todo_and_keeps_notes():
    await _call(
        todos=[
            {"content": "a"},
            {"content": "b"},
            {"content": "c"},
        ]
    )
    rows = await _rows()
    work = {t["content"]: t for t in rows if not todo_service.is_verify_todo(t)}
    for todo in work.values():
        await _call(action="patch", todo_id=todo["todo_id"], status="completed")

    # The caller's acceptance run names only "b" as failed.
    await _call(
        action="patch",
        todo_id=work["b"]["todo_id"],
        status="pending",
        notes="test_b failed: assert 1 == 2",
    )

    rows = await _rows()
    by_content = {t["content"]: t for t in rows}
    assert by_content["a"]["status"] == "completed"
    assert by_content["c"]["status"] == "completed"
    assert by_content["b"]["status"] == "pending"
    assert "assert 1 == 2" in by_content["b"]["notes"]

    from agent.middlewares.todo_continuation.core import _build_status_block

    block = _build_status_block(rows)
    assert "notes: test_b failed" in block


# ── conditional parallel wording (plan shape) ───────────────────────────────


@pytest.mark.asyncio
async def test_a_single_unlinked_item_gets_the_plain_verify_wording():
    await _call(todos=[{"content": "solo"}])
    rows = await _rows()
    assert rows[-1]["content"] == todo_service._VERIFY_BASE_BY_LANG["en"]


@pytest.mark.asyncio
async def test_two_work_items_earn_the_parallel_supplement():
    await _call(todos=[{"content": "a"}, {"content": "b"}])
    rows = await _rows()
    assert rows[-1]["content"] == _VERIFY


@pytest.mark.asyncio
async def test_one_item_with_a_taskflow_link_earns_the_parallel_supplement():
    await _call(todos=[{"content": "solo", "flow_id": "flow-1", "step_id": "step-1"}])
    rows = await _rows()
    # The verify row itself has no flow link; the WORK row's link is what counts.
    assert rows[-1]["content"] == _VERIFY


@pytest.mark.asyncio
async def test_the_wording_follows_a_growing_plan():
    await _call(todos=[{"content": "solo"}])
    assert (await _rows())[-1]["content"] == todo_service._VERIFY_BASE_BY_LANG["en"]

    # Same plan grows to two items: the re-armed verify gains the supplement.
    await _call(todos=[{"content": "solo"}, {"content": "second"}])
    assert (await _rows())[-1]["content"] == _VERIFY


@pytest.mark.asyncio
async def test_concurrent_adds_leave_exactly_one_verify():
    """Two overlapping ``todo(action="add")`` calls must not insert two [VERIFY] rows.

    Regression for the GIC run ("the system inserted a duplicate [VERIFY]"): normalization is
    a read-then-insert, so two mutations interleaved between the read and the
    insert each appended their own verify todo.
    """

    async def add(content: str) -> None:
        # Yield once between the work-row insert and the normalization read so
        # both calls reach ``_normalize_verify`` before either inserts.
        await asyncio.sleep(0)
        await todo_service.TodoService.add_todo(_SID, content=content)

    await asyncio.gather(add("a"), add("b"))

    rows = await _rows()
    assert len([t for t in rows if todo_service.is_verify_todo(t)]) == 1
    assert sorted(t["content"] for t in rows if not todo_service.is_verify_todo(t)) == [
        "a",
        "b",
    ]


@pytest.mark.asyncio
async def test_concurrent_mutations_on_one_session_are_serialized(monkeypatch: pytest.MonkeyPatch):
    """Two todo mutations of one session must never enter the store together.

    The verify row is a read-then-insert, so unserialized mutations can both
    pass the check. This test blocks the FIRST mutation inside ``store.add_todo``
    and asserts the second has not reached the store yet.
    """
    entered = asyncio.Event()
    release = asyncio.Event()
    active = 0
    overlapped = False
    real_add = todo_store.add_todo

    async def gated_add(session_id, todo, **kwargs):
        nonlocal active, overlapped
        active += 1
        if active > 1:
            overlapped = True
        try:
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await real_add(session_id, todo, **kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(todo_store, "add_todo", gated_add)

    first = asyncio.create_task(todo_service.TodoService.add_todo(_SID, content="a"))
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = asyncio.create_task(todo_service.TodoService.add_todo(_SID, content="b"))
    await asyncio.sleep(0.05)

    assert not overlapped, "mutations for one session entered the store concurrently"
    release.set()
    await asyncio.gather(first, second)

    rows = await _rows()
    assert len([t for t in rows if todo_service.is_verify_todo(t)]) == 1
    assert sorted(t["content"] for t in rows if not todo_service.is_verify_todo(t)) == ["a", "b"]
