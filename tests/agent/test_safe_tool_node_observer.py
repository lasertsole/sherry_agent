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
    seen: list[tuple[object, ...]] = []

    def _boom(*args: object) -> None:
        seen.append(args)
        raise RuntimeError("observer exploded")

    hooks.register(hooks.TOOL_CALL_OBSERVED, _boom)
    try:
        assert (
            safe.SafeToolNode._observe(
                _Node(),
                {"name": "terminal", "args": {}},
                _Runtime(),
                time.monotonic(),
                error=True,
            )
            is None
        )
    finally:
        hooks.unregister(hooks.TOOL_CALL_OBSERVED)

    # The observer was actually invoked (and its failure swallowed), not skipped.
    assert len(seen) == 1
    assert seen[0][1] == "terminal"
    assert seen[0][4] is True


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
