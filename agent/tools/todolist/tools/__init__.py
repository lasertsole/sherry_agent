"""TodoList tool family: ``todowrite`` + ``todoread``.

``build_todolist_tools`` mirrors ``build_taskflow_tools``: it tags every tool
with ``handle_tool_error=True`` (business errors become readable text) and
``metadata={"scope": "main_only"}`` (the subagent tool-policy drops the family,
which matches the todolist skill's scope). It additionally injects the
``_TODOWRITE_FORMAT_RULES`` block into the ``todowrite`` description — the
description is part of the prompt, so the format/granularity/delegation rules
reach the model on every turn without a separate system-prompt edit.

The append is idempotent (guarded by a substring check) because
``build_main_tools`` may be called more than once per process.
"""

from langchain_core.tools import BaseTool

from .todowrite import _FANOUT_REMINDER, todowrite
from .todoread import todoread

_TODOWRITE_FORMAT_RULES = """

## Todo Format (MANDATORY)

Each todo title MUST encode four elements: WHERE, WHY, HOW, and EXPECTED RESULT.
Format: "[WHERE] [HOW] to [WHY] - expect [RESULT]"

## Local Actions (PREFER THESE)
Every todo has a stable `todo_id`, shown as `#N` in the system reminder and tool results.
- patch: `{"action": "patch", "todo_id": N, "content": "...", "status": "..."}` changes one todo in place.
- add: `{"action": "add", "content": "...", "after_todo_id": N}` appends when after_todo_id is omitted, or inserts after #N.
- remove: `{"action": "remove", "todo_id": N}` deletes one todo.
- reattach: `{"action": "reattach", "todo_id": N, "flow_id": "..."}` binds a todo as an orphan flow's GC root.
- list_orphans: `{"action": "list_orphans"}` lists active flows with no active todo root.
Use local actions for edits: replace rewrites the whole list and gives every row a new todo_id.
Never identify a todo by position; positions change when an item is inserted.

## Granularity Rules
Each todo MUST be a single atomic action completable in 1-3 tool calls.
**Size test**: Can you complete this todo by editing one file or running one command?
If not, it's too big — split it.

## Orchestrator Rules (MANDATORY)
- One in_progress at a time. Complete it before starting the next.
- Mark completed immediately after finishing each item.
- delegation="subagent" todos: spawn subagent FIRST, then set subagent_id.
- Do NOT mark completed while subagent is still running (Transition Barrier).
- Do NOT mark completed without running acceptance criteria (Sisyphus).

## Delegation Fields (optional but recommended)
- category: quick|deep|ultrabrain|visual|git|writing — routing verdict for subagent dispatch
- delegation: self|subagent — whether this todo should be delegated
- subagent_id: set after dispatching a subagent (use the child_session_key returned by sessions_spawn)

## DAG / TaskFlow Fields (optional)
- plan_ref: plan file path — session-scoped workspace/sessions/<session_id>/plans/*.md
- flow_id: linked TaskFlow flow id (DAG lives in TaskFlow, not in todos.db)
- step_id: linked TaskFlow step id (e.g. step-2); read its status via taskflow_inspect(action="summary")
- To declare dependencies, call taskflow_step(action="run_task", ..., depends_on=[...]); do NOT
  re-implement DAG/frontier scheduling in the todolist layer
"""

_TODOLIST_TOOLS: list[BaseTool] = [todowrite, todoread]

_READ_ONLY_TODOLIST: set[str] = {"todoread"}
# ``todowrite`` is action-based: replace/patch/reattach/list_orphans are
# repeat-safe; add/remove are not (a replay would duplicate or fail).
_IDEMPOTENT_TODOLIST: set[str] = {"todoread"}
_IDEMPOTENT_ACTIONS_TODOLIST: dict[str, set[str]] = {
    "todowrite": {"replace", "patch", "reattach", "list_orphans"},
}


def build_todolist_tools() -> list[BaseTool]:
    """Build and return the todowrite/todoread tools for main-agent wiring.

    Each tool declares its ``idempotent`` metadata (``todoread`` is a pure read;
    ``todowrite`` declares per-action repeat safety) for ToolGuardrails.
    ``side_effect_scope`` still distinguishes the read from the session write.
    """
    for t in _TODOLIST_TOOLS:
        t.handle_tool_error = True
        metadata = {
            **(t.metadata or {}),
            "scope": "main_only",
            "concurrent_safe": t.name in _READ_ONLY_TODOLIST,
            "compactable": False,
            "prune_summary": "todo",
            "idempotent": t.name in _IDEMPOTENT_TODOLIST,
            "side_effect_scope": "none" if t.name in _READ_ONLY_TODOLIST else "session",
        }
        actions = _IDEMPOTENT_ACTIONS_TODOLIST.get(t.name)
        if actions:
            metadata["idempotent_actions"] = tuple(sorted(actions))
        t.metadata = metadata
    # ``todowrite`` is the only todo-MUTATING tool: the post-compression todo
    # background review admits tools by this metadata marker, so ``todoread`` stays untagged
    # on purpose (the fork receives the current list in its prompt).
    todowrite.metadata = {**(todowrite.metadata or {}), "todo_update": True}
    if _TODOWRITE_FORMAT_RULES not in todowrite.description:
        todowrite.description += _TODOWRITE_FORMAT_RULES
    return list(_TODOLIST_TOOLS)


__all__ = [
    "_FANOUT_REMINDER",
    "_TODOLIST_TOOLS",
    "_TODOWRITE_FORMAT_RULES",
    "build_todolist_tools",
    "todowrite",
    "todoread",
]
