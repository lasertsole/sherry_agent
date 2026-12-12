"""Wiring + read action for the merged ``todo`` tool family.

Covers acceptance checks:
1. ``build_main_tools()`` exposes ``todo`` and the two merged TaskFlow tools
   (``taskflow`` + ``taskflow_inspect``).
2. the single tool carries ``handle_tool_error=True`` and a complete metadata
   contract (``scope=both``, mixed read/write).
3. ``todo(action="read")`` returns the JSON list, or ``"No todos found."`` when empty.
4. the builder appends the ``_TODOWRITE_FORMAT_RULES`` block to the ``todo``
   description, exactly once (idempotent across repeated builds).

``build_main_tools_real`` is the stub-tolerant loader from conftest: the real
``_MAIN_TOOLS_BUILDERS`` wiring is asserted even when the subagent suite's
``lambda: []`` stub is installed in the same process.
"""

from tests.agent.tools._helpers import meta
from agent.tools.taskflow.tools._shared import tool_coroutine
import json
import sys

import pytest

from agent.tools.todolist.tools import build_todolist_tools

tools_module = sys.modules["agent.tools.todolist.tools"]
service_module = sys.modules["agent.tools.todolist.service"]

_TASKFLOW_NAMES = [
    "taskflow",
    "taskflow_inspect",
]

pytestmark = [pytest.mark.unit]


def test_build_main_tools_contains_todolist_and_taskflow(build_main_tools_real):
    """Given the main toolset, When built, Then it has both families."""
    names = [t.name for t in build_main_tools_real()]

    assert "todo" in names
    for taskflow_name in _TASKFLOW_NAMES:
        assert taskflow_name in names, f"taskflow family was dropped: {taskflow_name} missing"
    assert "todowrite" not in names
    assert "todoread" not in names
    assert "taskflow_flow" not in names
    assert "taskflow_step" not in names


def test_builder_returns_one_tool_with_metadata_and_handle_tool_error():
    tools = build_todolist_tools()
    assert [t.name for t in tools] == ["todo"]
    for tool in tools:
        assert tool.handle_tool_error is True, f"{tool.name} missing handle_tool_error"
        assert meta(tool).get("scope") == "both", f"{tool.name} scope mismatch"


def test_metadata_declares_idempotency_and_preserves_todo_update():
    """The mixed tool declares per-action repeat safety and the nudge marker."""
    tools = {t.name: t for t in build_todolist_tools()}
    todo = tools["todo"]

    assert meta(todo)["idempotent"] is False
    assert meta(todo)["concurrent_safe"] is False
    assert meta(todo)["side_effect_scope"] == "session"
    assert set(meta(todo)["idempotent_actions"]) == {
        "replace",
        "patch",
        "reattach",
        "list_orphans",
        "read",
    }
    assert meta(todo)["todo_update"] is True
    expected = {
        "scope": "both",
        "idempotent": False,
        "side_effect_scope": "session",
        "todo_update": True,
        "idempotent_actions": (
            "list_orphans",
            "patch",
            "read",
            "reattach",
            "replace",
        ),
        "concurrent_safe": False,
        "compactable": False,
        "prune_summary": "todo",
    }
    # ``ensure_tool_metadata`` completes the optional schema fields when the
    # tool is registered through ``build_main_tools``. That fill is legitimate
    # and order-dependent (a test that builds the real tool list first leaves
    # it on the module-level singleton), so the declared contract is compared
    # exactly while those schema defaults are merely allowed on top.
    extras = set(meta(todo)) - set(expected)
    assert extras <= {"caller_scope", "destructive", "delegation_pressure", "high_risk"}, extras
    assert {key: meta(todo)[key] for key in expected} == expected


def test_todo_description_includes_e2_rules_exactly_once():
    """The format block is appended once, even across repeated builds."""
    built = {t.name: t for t in build_todolist_tools()}
    description = built["todo"].description

    assert description.endswith(tools_module._TODOWRITE_FORMAT_RULES)
    assert description.count(tools_module._TODOWRITE_FORMAT_RULES) == 1

    # Structural markers the model/parser dispatch on.
    assert "WHERE" in description
    assert "EXPECTED RESULT" in description
    assert "in_progress" in description
    assert "flow_id" in description
    assert "step_id" in description

    # Idempotent: a second build must not duplicate the appended block.
    again = {t.name: t for t in build_todolist_tools()}["todo"].description
    assert again == description
    assert again.count(tools_module._TODOWRITE_FORMAT_RULES) == 1


@pytest.mark.asyncio
async def test_todo_read_returns_no_todos_found_when_empty(monkeypatch: pytest.MonkeyPatch):
    async def _empty(_session_id: str) -> list[dict]:
        return []

    monkeypatch.setattr(service_module.TodoService, "get_todos", staticmethod(_empty))
    tools = {t.name: t for t in build_todolist_tools()}

    output = await tool_coroutine(tools["todo"])(action="read", session_id="sess-empty")

    assert output == "No todos found."


@pytest.mark.asyncio
async def test_todo_read_returns_json_list_when_populated(monkeypatch: pytest.MonkeyPatch):
    todos = [{"content": "step", "status": "in_progress", "priority": "high"}]

    async def _populated(_session_id: str) -> list[dict]:
        return todos

    monkeypatch.setattr(service_module.TodoService, "get_todos", staticmethod(_populated))
    tools = {t.name: t for t in build_todolist_tools()}

    output = await tool_coroutine(tools["todo"])(action="read", session_id="sess-full")

    assert json.loads(output) == todos
