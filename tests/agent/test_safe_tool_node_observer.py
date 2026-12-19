"""The SafeToolNode observer seam used by eval tool accounting."""

from __future__ import annotations

import time

import pytest

import agent.safe_tool_node as safe
from runtime import hooks

pytestmark = [pytest.mark.unit]


class _Tool:
    metadata = {"delegation_pressure": "count"}


class _Runtime:
    config = {"configurable": {"session_id": "from-config"}}
    state = {"session_id": "from-state"}


class _Node:
    """Just enough of SafeToolNode for the unbound ``_observe`` method."""

    def __init__(self, tools: dict[str, object] | None = None) -> None:
        self.tools_by_name = {"terminal": _Tool()} if tools is None else tools


def test_observer_receives_session_tool_args_and_metadata() -> None:
    seen: list[tuple[object, ...]] = []
    hooks.register(hooks.TOOL_CALL_OBSERVED, lambda *args: seen.append(args))
    try:
        safe.SafeToolNode._observe(
            _Node(),
            {"name": "terminal", "args": {"commands": ["grep -rn x ."]}},
            _Runtime(),
            time.monotonic(),
            error=False,
        )
    finally:
        hooks.unregister(hooks.TOOL_CALL_OBSERVED)

    assert seen
    session_id, tool_name, args, metadata, error, duration_ms = seen[0]
    assert session_id == "from-state", "state-first session resolution"
    assert tool_name == "terminal"
    assert args == {"commands": ["grep -rn x ."]}
    assert metadata == {"delegation_pressure": "count"}
    assert error is False
    assert float(duration_ms) >= 0.0


def test_observer_is_a_noop_when_nobody_registered_it() -> None:
    hooks.unregister(hooks.TOOL_CALL_OBSERVED)

    safe.SafeToolNode._observe(
        _Node(), {"name": "terminal", "args": {}}, _Runtime(), time.monotonic(), error=False
    )


def test_observer_failure_never_escapes() -> None:
    def _boom(*_args: object) -> None:
        raise RuntimeError("observer exploded")

    hooks.register(hooks.TOOL_CALL_OBSERVED, _boom)
    try:
        safe.SafeToolNode._observe(
            _Node(), {"name": "terminal", "args": {}}, _Runtime(), time.monotonic(), error=True
        )
    finally:
        hooks.unregister(hooks.TOOL_CALL_OBSERVED)


def test_unknown_tool_metadata_is_empty() -> None:
    seen: list[tuple[object, ...]] = []
    hooks.register(hooks.TOOL_CALL_OBSERVED, lambda *args: seen.append(args))
    try:
        safe.SafeToolNode._observe(
            _Node({}), {"name": "ghost", "args": {}}, _Runtime(), time.monotonic(), error=False
        )
    finally:
        hooks.unregister(hooks.TOOL_CALL_OBSERVED)

    assert seen[0][3] == {}


def test_batch_observer_receives_whole_tool_call_array() -> None:
    seen: list[tuple[object, ...]] = []
    hooks.register(hooks.TOOL_BATCH_OBSERVED, lambda *args: seen.append(args))
    try:
        calls = [
            {"name": "read_file", "args": {"file_path": "a.py"}},
            {"name": "patch_file", "args": {"patch": "*** Begin Patch"}},
            {"name": "terminal", "args": {"commands": ["pytest -q"]}},
        ]
        safe.SafeToolNode._observe_batch(_Node(), calls, "session-1")
    finally:
        hooks.unregister(hooks.TOOL_BATCH_OBSERVED)

    assert len(seen) == 1
    session_id, names, size = seen[0]
    assert session_id == "session-1"
    assert names == ["read_file", "patch_file", "terminal"]
    assert size == 3


def test_batch_observer_is_noop_when_unregistered() -> None:
    hooks.unregister(hooks.TOOL_BATCH_OBSERVED)
    safe.SafeToolNode._observe_batch(_Node(), [{"name": "read_file", "args": {}}], "s")

    assert hooks.resolve(hooks.TOOL_BATCH_OBSERVED) is None


def test_batch_observer_failure_never_escapes() -> None:
    def _boom(*_args: object) -> None:
        raise RuntimeError("batch observer exploded")

    hooks.register(hooks.TOOL_BATCH_OBSERVED, _boom)
    try:
        assert hooks.resolve(hooks.TOOL_BATCH_OBSERVED) is _boom
        safe.SafeToolNode._observe_batch(_Node(), [{"name": "terminal", "args": {}}], "s")
    finally:
        hooks.unregister(hooks.TOOL_BATCH_OBSERVED)

    assert hooks.resolve(hooks.TOOL_BATCH_OBSERVED) is None
