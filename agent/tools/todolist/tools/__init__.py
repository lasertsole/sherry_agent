"""TodoList tool family: a single ``todo`` tool.

``build_todolist_tools`` mirrors ``build_taskflow_tools``: it tags the tool with
``handle_tool_error=True`` (business errors become readable text) and a complete
metadata contract (``scope=main_only`` so the subagent tool-policy drops the
family, matching the todolist skill's scope). It additionally injects the
``_TODOWRITE_FORMAT_RULES`` block into the ``todo`` description — the description
is part of the prompt, so the format/granularity/delegation rules reach the model
on every turn without a separate system-prompt edit.

The append is idempotent (guarded by a substring check) because
``build_main_tools`` may be called more than once per process.
"""

from langchain_core.tools import BaseTool

from .todowrite import _FANOUT_REMINDER, todo

_TODOWRITE_FORMAT_RULES_BLOCK = _TODOWRITE_FORMAT_RULES = """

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
- Do NOT mark completed without running acceptance criteria (completion verification).

## Delegation Fields (optional but recommended)
- category: quick|deep|ultrabrain|visual|git|writing — routing verdict for subagent dispatch
- delegation: self|subagent — whether this todo should be delegated
- subagent_id: set after dispatching a subagent (use the child_session_key returned by sessions_spawn)

## DAG / TaskFlow Fields (optional)
- plan_ref: plan file path — session-scoped workspace/sessions/<session_id>/plans/*.md
- flow_id: linked TaskFlow flow id (DAG lives in TaskFlow, not in todos.db)
- step_id: linked TaskFlow step id (e.g. step-2); read its status via taskflow_inspect(action="summary")
- To declare dependencies, call taskflow(action="run_task", ..., depends_on=[...]); do NOT
  re-implement DAG/frontier scheduling in the todolist layer
"""

_TODOWRITE_FORMAT_RULES = _TODOWRITE_FORMAT_RULES_BLOCK


_TODOLIST_TOOLS: list[BaseTool] = [todo]

# ``todo`` is action-based: replace/patch/reattach/list_orphans/read are
# repeat-safe; add/remove are not (a replay would duplicate or fail).
# ``read`` joins the repeat-safe set now that the reader is a todo action.
_IDEMPOTENT_ACTIONS_TODO = {
    "replace",
    "patch",
    "reattach",
    "list_orphans",
    "read",
}


def build_todolist_tools() -> list[BaseTool]:
    """Build the main-agent ``todo`` tool with a complete metadata contract.

    The tool is mixed read/write, so ``concurrent_safe=False`` (a whole-tool
    claim; per-action parallelism is deliberately not modelled). It declares
    per-action repeat safety for ToolGuardrails and the ``todo_update`` marker
    consumed by the post-compression background review.
    """
    todo.handle_tool_error = True
    todo.metadata = {
        **(todo.metadata or {}),
        "scope": "main_only",
        "concurrent_safe": False,
        "compactable": False,
        "prune_summary": "todo",
        "idempotent": False,
        "idempotent_actions": tuple(sorted(_IDEMPOTENT_ACTIONS_TODO)),
        "side_effect_scope": "session",
        "todo_update": True,
    }
    if _TODOWRITE_FORMAT_RULES not in todo.description:
        todo.description += _TODOWRITE_FORMAT_RULES
    return list(_TODOLIST_TOOLS)


__all__ = [
    "_FANOUT_REMINDER",
    "_IDEMPOTENT_ACTIONS_TODO",
    "_TODOLIST_TOOLS",
    "_TODOWRITE_FORMAT_RULES",
    "build_todolist_tools",
    "todo",
]
