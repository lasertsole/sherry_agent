"""Synthesize PTC success_steps from the main agent trajectory.

Standalone todolists have no subagent handoffs, so the normal PTC compile path
sees an empty ``aggregated_handoff.success_steps``. The trajectory stores one
merged event per tool call: ``tool_start`` contributes the tool name (and
occasionally args), ``tool_end`` contributes the tool result. ``todo``
results carry the read-back todo list with stable ``todo_id`` values, so
diffing consecutive results reveals each todo's ``in_progress -> done`` window
and the work tools inside it become that todo's success procedure.

All parsing is fail-open: an unreadable trajectory or non-standard payload
yields an empty list and PTC simply skips compilation.
"""

from __future__ import annotations

import json
import re
from typing import Any

from loguru import logger

_ACTIVE_STATUSES = frozenset({"in_progress", "in-progress", "started", "running"})
_DONE_STATUSES = frozenset({"done", "completed", "complete"})
_TERMINAL_STATUSES = _DONE_STATUSES | frozenset({"cancelled", "canceled"})
_SKIP_TOOLS = frozenset({"todo"})


def _decode_json_prefix(value: Any) -> Any:
    """Decode the JSON value at the start of a tool result, ignoring trailers."""
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    starts = [pos for pos in (text.find("["), text.find("{")) if pos >= 0]
    if not starts:
        return None
    decoder = json.JSONDecoder()
    for start in sorted(starts):
        try:
            parsed, _ = decoder.raw_decode(text[start:])
        except ValueError:
            continue
        return parsed
    return None


def _extract_todos(value: Any) -> tuple[list[dict[str, Any]], bool]:
    """Return ``(todos, is_full_list)`` from a tool result or args value."""
    parsed = _decode_json_prefix(value)
    if isinstance(parsed, list):
        todos = [item for item in parsed if isinstance(item, dict)]
        return todos, True
    if not isinstance(parsed, dict):
        return [], False
    for key in ("todos", "items", "results"):
        nested = parsed.get(key)
        if isinstance(nested, list):
            return [item for item in nested if isinstance(item, dict)], True
    nested = parsed.get("todo")
    if isinstance(nested, dict):
        return [nested], False
    if any(key in parsed for key in ("content", "status", "todo_id")):
        return [parsed], False
    return [], False


def _todo_key(todo: dict[str, Any]) -> str:
    todo_id = str(todo.get("todo_id") or "").strip()
    if todo_id:
        return f"#{todo_id}"
    content = str(todo.get("content") or "").strip()
    return f"content:{content}" if content else ""


def _step_id(todo: dict[str, Any], index: int) -> str:
    todo_id = str(todo.get("todo_id") or "").strip()
    if todo_id:
        return f"todo-{todo_id}"
    content = str(todo.get("content") or "").strip()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", content).strip("-")[:40]
    return f"todo-{slug or 'item'}-{index}"


def _is_standalone(todo: dict[str, Any]) -> bool:
    return not str(todo.get("flow_id") or "").strip()


def _todo_state(todo: dict[str, Any], index: int) -> dict[str, Any]:
    status = str(todo.get("status") or "").strip().lower()
    return {
        "key": _todo_key(todo),
        "step_id": _step_id(todo, index),
        "content": str(todo.get("content") or "").strip(),
        "status": status,
        "flow_id": str(todo.get("flow_id") or "").strip(),
    }


def _transitions_from_event(
    event: dict[str, Any], states: dict[str, dict[str, Any]]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Diff a todo result against the last known todo state."""
    payload = event.get("payload") or {}
    raw_args = payload.get("args")
    args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
    parsed, full_list = _extract_todos(payload.get("result"))
    if not parsed and args:
        parsed, full_list = _extract_todos(args.get("todos"))
    if not parsed:
        return states, []

    next_states = dict(states)
    new_keys = {_todo_key(todo) for todo in parsed}
    new_keys.discard("")
    if full_list:
        action = str(args.get("action") or "").strip().lower()
        if action not in {"add", "patch"}:
            for key in list(next_states):
                if key not in new_keys:
                    del next_states[key]

    transitions: list[dict[str, Any]] = []
    for index, todo in enumerate(parsed, start=1):
        state = _todo_state(todo, index)
        key = state["key"]
        if not key:
            continue
        previous = next_states.get(key)
        next_states[key] = state
        if previous is None or previous.get("status") == state["status"]:
            continue
        transitions.append(
            {
                **state,
                "previous_status": str(previous.get("status") or ""),
                "seq": int(event.get("seq") or 0),
                "ts": str(event.get("ts") or ""),
            }
        )
    return next_states, transitions


async def synthesize_todo_success_steps(session_id: str) -> list[dict[str, Any]]:
    """Build success_steps from the main agent trajectory, segmented by todo.

    Each returned step carries ``step_id`` (``todo-<id>``), ``tool``, ``step``
    (the todo content), ``flow_id`` (empty), and the tool ``args``/``params``
    captured by the trajectory. An empty list means no usable in_progress/done
    transition exists — the caller skips PTC compile without failing the turn.
    """
    if not session_id:
        return []
    try:
        # agent/** must not import server/**; the server assembly registers the
        # reader as a runtime hook. No hook means no ledger in this process.
        from runtime import hooks

        reader = hooks.resolve(hooks.READ_TRAJECTORY)
        if reader is None:
            return []
        trajectory = await reader(session_id, limit=10000)
    except Exception:
        logger.debug("PTC synthesis: trajectory read failed for {}", session_id, exc_info=True)
        return []
    if not trajectory:
        return []

    events = [
        event
        for event in trajectory
        if isinstance(event, dict) and event.get("kind") == "tool_start"
    ]
    events.sort(key=lambda event: int(event.get("seq") or 0))

    states: dict[str, dict[str, Any]] = {}
    active: dict[str, dict[str, Any]] = {}
    success_steps: list[dict[str, Any]] = []

    for event in events:
        raw_payload = event.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        tool_name = str(payload.get("tool_name") or "").strip()
        seq = int(event.get("seq") or 0)
        if tool_name == "todo":
            states, transitions = _transitions_from_event(event, states)
            for transition in transitions:
                status = transition["status"]
                key = transition["key"]
                if not _is_standalone(transition):
                    active.pop(key, None)
                    continue
                if status in _ACTIVE_STATUSES:
                    active[key] = {
                        "step_id": transition["step_id"],
                        "content": transition["content"],
                        "seq": seq,
                    }
                elif status in _TERMINAL_STATUSES:
                    active.pop(key, None)
            continue

        if not tool_name or tool_name in _SKIP_TOOLS or not active:
            continue
        # Agent focus is typically one todo at a time. When several todos are
        # in progress, attribute the tool to the most recently started one.
        target = max(active.values(), key=lambda item: item["seq"])
        raw_tool_args = payload.get("args")
        args: dict[str, Any] = raw_tool_args if isinstance(raw_tool_args, dict) else {}
        success_steps.append(
            {
                "step_id": target["step_id"],
                "tool": tool_name,
                "step": target["content"],
                "flow_id": "",
                "args": args,
                "params": args,
            }
        )

    return success_steps


__all__ = ["synthesize_todo_success_steps"]
