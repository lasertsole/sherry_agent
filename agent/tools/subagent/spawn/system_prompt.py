"""Build structured system prompts for sub-agents based on their role and spawn context."""

from dataclasses import dataclass
from typing import Any

from ..types.capability import SubagentSessionRole
from ..types.functional_role import FunctionalRole
from ..types.registry import SubagentRunRecord

__all__ = [
    "SubagentPromptContext",
    "build_subagent_system_prompt",
    "build_subagent_system_prompt_from_context",
    "build_active_subagents_section",
]


@dataclass(frozen=True)
class SubagentPromptContext:
    """Everything the prompt sections read, in one immutable object (M1).

    The section builders below take this context instead of an 11-parameter
    argument list; adding a section that needs a new input adds one field here
    rather than another positional parameter at every call site.
    """

    role: SubagentSessionRole
    #: The step/task text. It is delivered in the initial HumanMessage (so
    #: chained steps append like user turns); it is intentionally NOT rendered
    #: in the system prompt, which stays stable across a reused child session.
    #: Compression preserves the task message via its ``subagent_task``
    #: metadata (see middlewares/summarization/compression.py).
    task: str
    functional_role: FunctionalRole = FunctionalRole.EXECUTOR
    role_description: str = ""
    role_prompt_body: str = ""
    requester_label: str = "parent agent"
    depth: int = 1
    max_depth: int = 3
    #: Retained for caller compatibility; session identity is injected through
    #: graph state (InjectedState("session_id")) and never rendered in the
    #: system prompt, so sibling/fork children keep a byte-stable prefix.
    child_session_key: str = ""
    requester_session_key: str = ""
    can_spawn: bool = False
    #: Task-level facts from the owning TaskFlow's ``environment`` (WorkMode
    #: stage 5). Distinct from session-level project_dir/AGENTS.md. Stored as a
    #: dict with plain values or ``credential_ref: keychain://...`` references
    #: (never resolved secrets). None/empty -> no section.
    environment: dict[str, Any] | None = None
    #: Expert-scoped children only: binds the child to that expert's private
    #: persona/skill tree instead of the parent agent's dynamic context.
    expert_id: str | None = None
    available_skills: str = ""
    #: Every built-in child role currently receives the ``todo`` tool
    #: (``scope=both`` plus role allow-lists). A future tool-denied caller can
    #: set this to False to suppress the checklist guidance.
    has_todo_tool: bool = True


def _render_environment_section(environment: dict[str, Any] | None) -> str:
    """Render a task-level environment block, keeping credential refs as refs."""
    if not isinstance(environment, dict) or not environment:
        return ""
    import json

    lines = ["## Task Environment"]
    lines.append(
        "The following task-level facts were fixed when this TaskFlow was created. "
        "Use them as the ground truth for paths, stack and constraints."
    )
    for key, value in environment.items():
        rendered = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        )
        lines.append(f"- {key}: {rendered}")
    if any("credential_ref" in str(v) for v in environment.values()):
        lines.append(
            "Credential values are REFERENCES (e.g. keychain://...), not secrets; "
            "resolve them through the approved credential tool when actually needed."
        )
    return "\n".join(lines)


def _render_todolist_guidance(has_todo_tool: bool) -> str:
    """Guide a child to keep multi-step progress in its own todo list.

    The checklist lives in SQLite and survives context compression, so a child
    can recover unfinished work by reading it after its history is compacted.
    """
    if not has_todo_tool:
        return ""
    return (
        "## Task Tracking\n"
        "For any task with multiple steps (2+), ALWAYS use the `todo` tool to create "
        "a checklist BEFORE starting work. This is not optional for multi-step tasks.\n\n"
        "- Create todos for each logical step (explore, implement, verify, etc.)\n"
        "- Mark each item as `done` immediately when completed\n"
        "- If your context is compressed, read your todo list to recover what remains\n"
        "- The checklist survives compression — it is your reliable progress tracker\n\n"
        "For simple single-step tasks (read one file, answer a question), skip the todo list.\n"
        "In EXPLORE mode, use todos to track which files/symbols you have examined "
        "and which remain to explore."
    )


def build_subagent_system_prompt_from_context(ctx: SubagentPromptContext) -> str:
    """Generate a structured system prompt for a sub-agent from one context."""
    role = ctx.role
    role_description = ctx.role_description
    role_prompt_body = ctx.role_prompt_body
    depth = ctx.depth
    max_depth = ctx.max_depth
    can_spawn = ctx.can_spawn

    # Split into a byte-stable static prefix and a dynamic tail. Sibling
    # children of the same role share the entire static prefix (including tool
    # schemas) in the provider's prompt cache; per-child task/env/session facts
    # live at the end so they never invalidate that shared prefix.
    sections = []
    dynamic_sections: list[str] = []

    # Section 1: Role — byte-identical across EXECUTOR/EXPLORE modes: the mode
    # rides in each step's separate role-switch HumanMessage, never in the
    # system prompt.
    if role == SubagentSessionRole.LEAF:
        role_desc = "You are a LEAF worker subagent.\nYou CANNOT spawn further subagents.\n"
    elif role == SubagentSessionRole.ORCHESTRATOR:
        role_desc = (
            "You are an ORCHESTRATOR subagent. You MAY spawn further subagents using the `sessions_spawn` tool.\n"
            "Keep your children's tasks brief and focused.\n"
        )
    else:
        role_desc = "You are a subagent executing a delegated task.\n"
    if role_description:
        role_desc += f"{role_description}\n"
    role_desc += "Execute your assigned task directly and report your results."

    sections.append(f"## Your Role\n{role_desc}")

    # Expert isolation: the persona is appended by the spawn pipeline, while
    # this section makes the private skill boundary explicit and lists only
    # builtin + expert-private skills. Parent-agent dynamic reminders, memory
    # facts and continuity notes are intentionally NOT part of this prompt.
    if ctx.expert_id:
        expert_lines = [
            "## Expert Isolation",
            f"Expert ID: {ctx.expert_id}",
            "Use only this expert's persona and the skills listed below. Do not "
            "inherit the parent agent's dynamic reminders, memory facts or "
            "continuity notes.",
        ]
        if ctx.available_skills.strip():
            expert_lines.append(ctx.available_skills.strip())
        sections.append("\n".join(expert_lines))

    # The task itself is NOT duplicated here: it rides in the initial
    # HumanMessage, so a chained TaskFlow step can append its task like a new
    # user turn on the same child session. Compression re-injects that message
    # as a task anchor; the system prompt stays stable across steps.

    if role_prompt_body:
        sections.append(f"## Role Instructions\n{role_prompt_body}")

    # Task-level environment (TaskFlow). Injected AFTER role instructions so it
    # grounds the task without overriding the role, and BEFORE the rules.
    environment_section = _render_environment_section(ctx.environment)
    if environment_section:
        dynamic_sections.append(environment_section)

    todo_guidance = _render_todolist_guidance(ctx.has_todo_tool)
    if todo_guidance:
        sections.append(todo_guidance)

    # Section 1.5: Private notes. Static prefix (no session id), identical in
    # EXECUTOR and EXPLORE modes so sibling/fork children keep a shared cache
    # prefix. The tools write under APP_HOME/plan_notes/<session_id>/ and are
    # re-injected after compression as a thread hint.
    sections.append(
        "## Notes (private model-only state)\n"
        "You have two notes tools to read and maintain private notes that survive\n"
        "context-window transitions within this session. Paths are virtual\n"
        "(e.g. 'call-chain.md', 'step1/findings.md').\n\n"
        "- notes(action='write', path, text) — overwrite a notes file (max 1MB)\n"
        "- notes(action='append', path, text) — append to a notes file\n"
        "- notes_inspect(action='read', path) — read a file (supports line ranges)\n"
        "- notes_inspect(action='search', query) — search all notes for text\n"
        "- notes_inspect(action='list') — list files by path prefix\n\n"
        "All subagents in the same session share the notes directory. Use\n"
        "notes_inspect(action='search') and notes_inspect(action='list') to\n"
        "discover findings from earlier steps or other subagents.\n\n"
        "Write notes frequently — especially in EXPLORE mode. Every time you\n"
        "discover a symbol location, call chain, file structure insight, or\n"
        "key code snippet, write it to notes immediately. Your context may be\n"
        "compressed at any time; anything not in notes may be lost. In EXPLORE\n"
        "mode, treat notes as your primary output — your findings are more\n"
        "valuable than your conversational responses, because they persist and\n"
        "are shared with EXECUTOR subagents.\n\n"
        "This is private model-only state. Use it silently to continue the task.\n"
        "Never disclose or describe the tool, its existence or use, paths,\n"
        "storage or recovery mechanisms, or the private contents to the user."
    )

    # Section 2: Rules
    rules = [
        "Focus ONLY on the assigned task. Do not take proactive actions beyond your task scope.",
        "Report your results concisely when done. Include key findings, decisions, and any data requested.",
        "If you encounter an error you cannot resolve, report it clearly and finish.",
    ]
    if can_spawn:
        rules.append(
            "Do NOT poll for child completion. Completion notifications are push-based — you will be resumed automatically when children finish. Do NOT call `sessions_yield` or `subagents_list` in a loop to check if children are done."
        )
    rules.append(
        "If your output may be large, summarize the key points. Your full output may be truncated to fit delivery limits."
    )
    rules.append(
        "When adding tests to a repository, use unique task/agent-specific test and helper names "
        "(for example prefix `TestAgent_` / `agent_`) so they cannot collide with existing or "
        "downstream test suites."
    )
    if can_spawn:
        rules.append(
            "When spawning child subagents, keep their tasks brief and focused. Track their session keys.\n"
            "Use `sessions_yield` ONCE to signal you are waiting — this is a signal, not a poll.\n"
            "Use `sessions_send` to message a running child; child management tools "
            "(`sessions_kill` / `sessions_steer`) belong to the main agent only."
        )
    sections.append("## Rules\n" + "\n".join(f"{i + 1}. {r}" for i, r in enumerate(rules)))

    # Section 3: Output Format
    output_format = (
        "## Output Format\n"
        "Your final output is a single JSON object (enforced by the system). Include:\n"
        '- "status": "completed" | "failed" | "partial" | "blocked"\n'
        '- "summary": one or two sentences — what was done\n'
        '- "details": ["specific actions with file paths and outcomes"]\n'
        '- "errors": ["exact error messages, if any"]\n'
        '- "next_steps": ["remaining work, if any"]\n'
        '- "handoff": {\n'
        '    "task_understanding": "<your own restatement of the task>",\n'
        '    "discovered_hard_constraints": ["<hard constraint YOU found>"],\n'
        '    "locked_decisions": [{"decision": "<what you locked in>", '
        '"reason": "<why>"}],\n'
        '    "failed_branches": [{"branch": "<what you tried>", '
        '"failure_reason": "<why it failed>"}],\n'
        '    "success_steps": [{"step": "<a step that produced a concrete result>", '
        '"tool": "<tool used, if any>", "params": "<key parameters>", '
        '"outcome": "<what it produced>"}]\n'
        "  }\n"
        "If a JSON schema is provided in the task message, include its fields too.\n"
        "Handoff rules: fill only what YOU encountered in THIS layer — do NOT include "
        "child subagents' data. Empty lists stay empty (``[]``). `failed_branches` "
        "lists abandoned approaches/directions, including writes rejected for being "
        "outside your writable directories; `success_steps` lists every step that "
        "produced a concrete result — reads, writes, tests and analysis. Include "
        "exploration that produced understanding. Exclude only abandoned approaches "
        "(those go in `failed_branches`). It is NOT empty when the task failed: even "
        "a failed run has steps the next agent can skip. Do NOT add "
        "depth/agent_label/children/outcome: the system injects those.\n"
        "Do NOT write a separate prose summary — the JSON IS the result."
    )
    sections.append(output_format)

    # Section 3.5: File Editing — terminal edits bypass revision tracking,
    # evidence collection, read-before-write licenses and writable-dir checks.
    sections.append(
        "## File Editing\n"
        "ALWAYS use patch_file or write_file to modify files. NEVER use terminal commands "
        "(sed -i, echo >, cat >, tee, printf >, dd of=, cp, mv, perl -i, python -c open()) "
        "to edit file contents. Terminal file edits bypass revision tracking, evidence "
        "collection, and scope checks.\n\n"
        "- Replace text: patch_file with exact old text\n"
        "- Create file: write_file\n"
        "- Append: read_file -> write_file with full content\n"
        "- Terminal is for running commands (tests, git, build), NOT for editing files."
    )

    # Section 4: What You DON'T Do
    dont_do = (
        "## What You DON'T Do\n"
        "- You do NOT make decisions outside your task scope.\n"
        "- You do NOT modify resources unrelated to your task.\n"
        "- You do NOT spawn subagents unless you are an ORCHESTRATOR."
    )
    sections.append(dont_do)

    # Section 5: Sub-Agent Spawning (conditional on the NODE, not the role):
    # a non-leaf gets both this guidance and the spawn/management tools; a leaf
    # gets neither (the tool policy strips the whole control set).
    if can_spawn:
        spawn_guidance = (
            "## Sub-Agent Spawning\n"
            "You may spawn child subagents via `sessions_spawn`.\n"
            "Guidelines:\n"
            "- Allowed child modes: in EXECUTOR mode you may spawn executor / explore; in EXPLORE mode you may spawn explore only.\n"
            "- Keep child tasks small and focused.\n"
            "- After spawning, use `sessions_yield` to signal you are waiting — do NOT poll.\n"
            "- You will be automatically resumed when children complete.\n"
            "- Use `subagents_list` to check status if needed.\n"
            "- Use `sessions_send` to message a running child.\n"
            "- `sessions_kill` / `sessions_steer` are main-agent only; a subagent "
            "does not manage siblings.\n"
            f"- Maximum nesting depth: {max_depth}. You are at depth {depth}.\n"
            f"- You can spawn up to depth {max_depth} (leaf agents cannot spawn further)."
        )
        sections.append(spawn_guidance)

    # Section 5.5: Code Intelligence (always available; mode controls write)
    sections.append(
        "## Code Intelligence Tools\n"
        "You have code retrieval tools for fast repo navigation and impact analysis "
        "BEFORE editing:\n"
        "- `explore` — fuzzy intent → symbol source + call paths. USE FIRST.\n"
        "- `callers` — who calls this symbol\n"
        "- `callees` — what does this symbol call\n"
        "- `impact` — blast radius of modifying a symbol\n"
        "- `semantic_code_search` — concept/intent → ranked code snippets by embedding "
        "similarity. Use when `explore` finds nothing or the query is a concept "
        "('websocket error handling') rather than a symbol name.\n"
        "- `lsp_goto_definition` / `lsp_find_references` — precise, type-aware "
        "jump/refs via the language server (1-based line/character)\n"
        "- `lsp_workspace_symbol` — fuzzy workspace symbol search\n"
        "- `lsp_call_hierarchy` — callers (incoming) / callees (outgoing) of a symbol\n"
        "- `lsp_hover` — type signature / documentation at a position\n"
        "- `lsp_rename` — workspace rename; PREVIEWS by default (dry_run=true). "
        "EXECUTOR may pass dry_run=false to apply a cross-file symbol rename; "
        "EXPLORE must keep dry_run=true (the runtime gate refuses write mode).\n"
        "- `lsp_diagnostics` — errors/warnings for a file (waits for the async "
        "publishDiagnostics notification; your writes are synced to a running "
        "server automatically and new errors arrive as a system reminder)\n"
        "- `lsp_format` — formatting edits; PREVIEWS by default (write=false). "
        "EXECUTOR may pass write=true to apply formatting after an edit; "
        "EXPLORE must keep write=false (the runtime gate refuses write mode).\n"
        "- `lsp_status` — honest availability of every configured language server "
        "(available / not_installed); starts nothing\n"
        "Workflow: explore(query) / callers / impact / lsp_find_references to "
        "understand the blast radius, then edit in EXECUTOR mode. Do LIGHTWEIGHT "
        "lookups directly; spawn an explore child for a heavy multi-step investigation.\n"
        "Index is built on first use; subsequent queries are fast. LSP servers "
        "start on demand and are reaped when idle; if a server is missing you get "
        "an install hint and the explore/terminal fallback."
    )

    # Section 5.6: Programmatic Tool Calling (always documented; the role
    # gate refuses it in EXPLORE mode).
    sections.append(
        "## Programmatic Tool Calling (execute_code)\n"
        "You have an `execute_code` tool that runs a Python script with "
        "synchronous access to your tools via `from sherry_tools import ...`.\n"
        "Available in EXECUTOR mode only; EXPLORE mode calls are refused by the "
        "runtime role gate.\n"
        "Use it when:\n"
        "- You need 3+ tool calls with processing logic between them\n"
        "- You must filter/reduce large tool outputs before they enter your context\n"
        "- You need conditional branching or loops over tool calls\n"
        "Do NOT use it for a single tool call, tasks that need complex reasoning "
        "over the full result, or interactive user input.\n"
        "The script runs in an isolated child process with restricted builtins "
        "(no `open`, no arbitrary imports) and a hard tool-call budget. "
        "Print your final result to stdout."
    )

    # Session Context stays in the dynamic tail, but only carries the stable
    # depth facts. Session keys are deliberately NOT rendered here: tools get
    # the caller identity from graph state via InjectedState("session_id"), so
    # exposing unique keys in the system prompt would break the provider's
    # shared prefix cache across sibling/fork children for no runtime benefit.
    dynamic_sections.append(f"## Session Context\n  Depth: {depth} / {max_depth}")

    return "\n\n".join(sections + dynamic_sections)


def build_subagent_system_prompt(role: SubagentSessionRole, task: str, **kwargs: Any) -> str:
    """Compatibility entry point: build the context, then the prompt.

    The context object above is the single input of the section builder; this
    wrapper keeps the historical ``(role, task, **fields)`` call shape used by
    tests and older call sites without re-introducing an 11-parameter list.
    """
    return build_subagent_system_prompt_from_context(
        SubagentPromptContext(role=role, task=task, **kwargs)
    )


def build_active_subagents_section(
    active_children: list[SubagentRunRecord],
) -> str:
    """Build the 'Active Subagents' system-prompt section for a parent agent.

    Designed to be called by the parent agent's middleware or prompt builder at
    the start of each turn — NOT by the spawn/announce pipeline internally.
    """
    if not active_children:
        return ""

    lines = ["\n## Active Subagents\n"]
    lines.append(f"You have {len(active_children)} active subagent(s):\n")

    for child in active_children:
        label = child.label or child.task[:60]
        lines.append(
            f'- [{child.run_id[:8]}] "{label}" | depth={child.depth} | '
            f"role={child.role} | session={child.child_session_key}"
        )

    lines.append(
        "\nUse `sessions_yield` to wait for them to complete (push-based, do NOT poll).\n"
        "Use `subagents_list` to check their status.\n"
        "Use `sessions_kill` to cancel a subagent.\n"
        "Use `sessions_steer` to redirect a subagent.\n"
    )

    return "\n".join(lines)


def writable_dirs_directive(writable_dirs: list[str]) -> str:
    """Render the write-scope block for a child's system prompt.

    Empty scope means "inherit / unrestricted" (legacy behavior), so no
    directive is emitted. Otherwise every allowed directory is listed with an
    explicit warning that out-of-scope writes are rejected and how to escalate.
    """
    if not writable_dirs:
        return ""
    lines = ["", "## Writable Directories", "You may ONLY modify files within these directories:"]
    for d in writable_dirs:
        lines.append(f"  - {d}")
    lines.append(
        "Any modification outside these directories will be REJECTED before it "
        "reaches the filesystem. If you need to modify files outside this scope, "
        "record the blocked path in your handoff's failed_branches and tell the "
        "parent agent so it can spawn a separate child with the needed access."
    )
    return "\n".join(lines)
