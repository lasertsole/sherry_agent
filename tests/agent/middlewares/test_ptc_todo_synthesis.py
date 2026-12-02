"""PTC success_steps synthesis from the main agent's standalone todolist trajectory."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent.middlewares.summarization.ptc_todo_synthesis import synthesize_todo_success_steps

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


class _Store:
    def __init__(self, events: list[dict[str, Any]] | None = None, error: Exception | None = None):
        self.events = events or []
        self.error = error

    async def read(self, _session_id: str, *, limit: int = 50, offset: int = 0) -> list[dict]:
        assert limit == 10000
        assert offset == 0
        if self.error:
            raise self.error
        return self.events


def _patch_store(monkeypatch, events: list[dict[str, Any]] | None = None, error=None) -> None:
    from runtime import hooks

    store = _Store(events, error)

    async def _read(session_id: str, *, limit: int = 50) -> list[dict]:
        return await store.read(session_id, limit=limit)

    # Replace the hook registry for this test so a server-assembled process
    # cannot leak its real reader into the unit suite (and vice versa).
    monkeypatch.setattr(
        hooks,
        "_registry",
        {**hooks._registry, hooks.READ_TRAJECTORY: _read},
    )


def _todo(todo_id: int, content: str, status: str = "pending", **extra: Any) -> dict[str, Any]:
    return {"todo_id": todo_id, "content": content, "status": status, **extra}


def _result(todos: list[dict[str, Any]]) -> str:
    """Real todowrite results are JSON with a trailing fan-out reminder."""
    return json.dumps(todos, ensure_ascii=False) + "\n\n[Fan-out reminder] ignore me"


def _event(
    seq: int,
    tool_name: str,
    *,
    result: str | None = None,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"tool_name": tool_name, "args": args or {}}
    if result is not None:
        payload["result"] = result
    return {
        "seq": seq,
        "ts": f"2026-12-02T00:00:{seq:02d}",
        "kind": "tool_start",
        "payload": payload,
    }


@pytest.mark.asyncio
async def test_synthesizes_todo_two_window_from_real_todowrite_results(monkeypatch) -> None:
    created = [
        _todo(1, "read config"),
        _todo(2, "write patch"),
        _todo(3, "run tests"),
    ]
    started = [
        _todo(1, "read config"),
        _todo(2, "write patch", "in_progress"),
        _todo(3, "run tests"),
    ]
    done = [
        _todo(1, "read config"),
        _todo(2, "write patch", "completed"),
        _todo(3, "run tests"),
    ]
    _patch_store(
        monkeypatch,
        [
            _event(1, "todowrite", result=_result(created)),
            _event(2, "read_file", args={"path": "before.txt"}),
            _event(3, "write_file", args={"path": "before.md"}),
            _event(4, "todowrite", result=_result(started)),
            _event(5, "read_file", args={"path": "config.json"}),
            _event(6, "read_file", args={"path": "main.py"}),
            _event(7, "write_file", args={"path": "patch.diff"}),
            _event(8, "todowrite", result=_result(done)),
            _event(9, "terminal", args={"command": "after"}),
        ],
    )

    steps = await synthesize_todo_success_steps("sess")

    assert [step["step_id"] for step in steps] == ["todo-2"] * 3
    assert [step["tool"] for step in steps] == ["read_file", "read_file", "write_file"]
    assert [step["args"] for step in steps] == [
        {"path": "config.json"},
        {"path": "main.py"},
        {"path": "patch.diff"},
    ]
    assert all(step["step"] == "write patch" for step in steps)
    assert all(step["flow_id"] == "" for step in steps)


@pytest.mark.asyncio
async def test_unfinished_todo_window_extends_to_trajectory_end(monkeypatch) -> None:
    _patch_store(
        monkeypatch,
        [
            _event(1, "todowrite", result=_result([_todo(1, "investigate")])),
            _event(2, "todowrite", result=_result([_todo(1, "investigate", "in_progress")])),
            _event(3, "read_file", args={"path": "a"}),
            _event(4, "write_file", args={"path": "b"}),
        ],
    )

    steps = await synthesize_todo_success_steps("sess")

    assert [step["tool"] for step in steps] == ["read_file", "write_file"]
    assert all(step["step_id"] == "todo-1" for step in steps)


@pytest.mark.asyncio
async def test_no_in_progress_transition_yields_nothing(monkeypatch) -> None:
    _patch_store(
        monkeypatch,
        [
            _event(1, "todowrite", result=_result([_todo(1, "instant", "completed")])),
            _event(2, "read_file", args={"path": "a"}),
        ],
    )

    assert await synthesize_todo_success_steps("sess") == []


@pytest.mark.asyncio
async def test_no_todowrite_yields_nothing(monkeypatch) -> None:
    _patch_store(
        monkeypatch,
        [_event(1, "read_file", args={"path": "a"}), _event(2, "write_file", args={"path": "b"})],
    )

    assert await synthesize_todo_success_steps("sess") == []


@pytest.mark.asyncio
async def test_empty_trajectory_yields_nothing(monkeypatch) -> None:
    _patch_store(monkeypatch, [])

    assert await synthesize_todo_success_steps("sess") == []


@pytest.mark.asyncio
async def test_concurrent_in_progress_tools_go_to_the_most_recent_todo(monkeypatch) -> None:
    pending = [_todo(1, "first"), _todo(2, "second")]
    first_active = [_todo(1, "first", "in_progress"), _todo(2, "second")]
    both_active = [_todo(1, "first", "in_progress"), _todo(2, "second", "in_progress")]
    second_done = [_todo(1, "first", "in_progress"), _todo(2, "second", "completed")]
    all_done = [_todo(1, "first", "completed"), _todo(2, "second", "completed")]
    _patch_store(
        monkeypatch,
        [
            _event(1, "todowrite", result=_result(pending)),
            _event(2, "todowrite", result=_result(first_active)),
            _event(3, "todowrite", result=_result(both_active)),
            _event(4, "read_file", args={"path": "for-second"}),
            _event(5, "todowrite", result=_result(second_done)),
            _event(6, "write_file", args={"path": "for-first"}),
            _event(7, "todowrite", result=_result(all_done)),
        ],
    )

    steps = await synthesize_todo_success_steps("sess")

    assert [(step["step_id"], step["tool"]) for step in steps] == [
        ("todo-2", "read_file"),
        ("todo-1", "write_file"),
    ]


@pytest.mark.asyncio
async def test_malformed_todowrite_args_are_skipped(monkeypatch) -> None:
    _patch_store(
        monkeypatch,
        [
            _event(1, "todowrite", args={"action": "replace", "todos": "not-a-list"}),
            _event(2, "read_file", args={"path": "a"}),
        ],
    )

    assert await synthesize_todo_success_steps("sess") == []


@pytest.mark.asyncio
async def test_trajectory_read_error_fails_open(monkeypatch) -> None:
    _patch_store(monkeypatch, error=RuntimeError("trajectory db down"))

    assert await synthesize_todo_success_steps("sess") == []


@pytest.mark.asyncio
async def test_legacy_args_only_todowrite_still_works(monkeypatch) -> None:
    pending = [{"content": "legacy step", "status": "pending"}]
    active = [{"content": "legacy step", "status": "in_progress"}]
    done = [{"content": "legacy step", "status": "done"}]
    _patch_store(
        monkeypatch,
        [
            _event(1, "todowrite", args={"action": "replace", "todos": pending}),
            _event(2, "todowrite", args={"action": "replace", "todos": active}),
            _event(3, "terminal", args={"command": "echo ok"}),
            _event(4, "todowrite", args={"action": "replace", "todos": done}),
        ],
    )

    steps = await synthesize_todo_success_steps("sess")

    assert len(steps) == 1
    assert steps[0]["tool"] == "terminal"
    assert steps[0]["step"] == "legacy step"
    assert steps[0]["step_id"].startswith("todo-legacy-step")


@pytest.mark.asyncio
async def test_missing_trajectory_hook_fails_open(monkeypatch) -> None:
    from runtime import hooks

    monkeypatch.setattr(hooks, "_registry", {})

    assert await synthesize_todo_success_steps("sess") == []
