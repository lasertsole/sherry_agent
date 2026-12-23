"""System prompt assembly."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

from loguru import logger
from skills.loader import get_skills_text
from config import WORKSPACE_DIR
from config.path import resolve_boulder_path, resolve_plan_path
from workspace import ALL_SYSTEM_FILE_NAMES
from workspace.file_sync import ensure_workspace_system_files
from workspace.intent_anchor_view import format_intent_anchor, read_intent_anchor

if TYPE_CHECKING:
    from runtime.data_provider import PromptDataProvider

MAX_FILE_CHARS: int = 20_000

# Absolute repo-root path (was cwd-relative); kept as a module attribute so tests can repoint it.
_BOULDER_PATH = resolve_boulder_path()
_ACTIVE_WORK_STATUSES = frozenset({"active", "paused"})

_TODO_ICONS: dict[str, str] = {
    "pending": "○",
    "in_progress": "◐",
    "completed": "●",
    "cancelled": "✕",
}

#: Blocked steps listed per flow in the board before the rest are counted.
_BLOCKED_DETAILS_MAX = 5

# First miss per provider method is logged once (mirrors runtime.hooks consumers).
_provider_misses_logged: set[str] = set()


def _resolve_provider(method: str) -> PromptDataProvider | None:
    """Resolve the prompt data provider, logging the first miss per method.

    The provider is registered by ``agent.core.init()`` at server boot; a
    process that never assembled the agent (unit tests, tooling) degrades the
    dynamic prompt blocks to empty instead of importing across package
    boundaries.
    """
    from runtime import data_provider

    provider = data_provider.get_prompt_data_provider()
    if provider is None and method not in _provider_misses_logged:
        _provider_misses_logged.add(method)
        logger.debug(
            "prompt builder: prompt data provider is not registered; '{}' degrades to empty",
            method,
        )
    return provider


def _read_todos_sync(session_id: str) -> list[dict]:
    """Read the session todo list synchronously via the prompt data provider."""
    provider = _resolve_provider("get_todos")
    return provider.get_todos(session_id) if provider is not None else []


#: Stable capability note appended to every system prompt: what a chat-side
#: file mention looks like and how to reach the file. It belongs to the CACHED
#: half of the prompt (the composer's ``@path`` chips are a UI convention, not
#: live state), so it is a constant, not a per-turn reminder.
FILE_REFERENCE_BLOCK = """## File References

User messages may carry `@path` file references (e.g. `@./src/foo.py`, or a
directory as `@./src/`) — the chat composer turns dragged or right-clicked
workspace files into them. Paths are relative to the session's working
directory; use `read_file` / `search_files` on the named path instead of
guessing a file's content from its name."""

#: Stable editing guidance appended to every system prompt. Multi-file changes
#: should go through ONE `patch_file` patch document (one preflight, one tool
#: call) rather than a sequence of single-file str_replace calls.
EDIT_TOOL_BLOCK = """## Editing Files

Use `patch_file` for targeted edits. Read a file before patching it.

When a change touches two or more files (or several hunks across files), use ONE
multi-file `patch_file` call with a `patch` document instead of a series of
single-file str_replace calls: it runs one atomic preflight and saves repeated
edit turns. If you are about to edit 2+ files in the same turn/phase, use this
form:

```
patch_file(patch="*** Begin Patch\n*** Update File: path/to/config.go\n@@\n-old line\n+new line\n*** Update File: path/to/linter.go\n@@\n-old line\n+new line\n*** End Patch")
```

The document supports `*** Update File`, `*** Add File`, `*** Delete File`,
and `*** Move to`; every `*** Update File` has one or more `@@` hunks of
context/`-`/`+` lines. Use the single-file str_replace form only for a small
change inside one file."""

SKILL_REFERENCE_BLOCK = """## Skill References

A user message may start a skill reference with `$name` (e.g. `$review`). When
it does, treat it as a request to use that skill: load it with `skill_view`
before doing the work. `$` is the composer's skill prefix, not a shell variable."""


def _build_todo_block(session_id: str) -> str:
    """Render the session todo list (with each stable #todo_id), or "" on failure."""
    try:
        todos = _read_todos_sync(session_id)
        if not todos:
            return ""
        # A finished plan is not "your working plan" any more. The DB rows stay
        # for skill review / VERIFY bookkeeping, but advertising a completed
        # list every turn (and after every compression) makes the model re-read
        # and sometimes re-open it. Render nothing once every todo is terminal.
        if all(todo.get("status") in {"completed", "cancelled"} for todo in todos):
            return ""
        # The approved plan's INTENT rides with the working plan: without this,
        # the model sees only tasks ("patch completion_judge.py") and can drift away
        # from the goal ("judge outage must fail closed") unnoticed. Read is
        # guarded separately so a broken anchor never drops the todo list.
        anchor_text = ""
        try:
            anchor = read_intent_anchor(session_id)
            if anchor:
                anchor_text = format_intent_anchor(anchor)
        except Exception as error:  # noqa: BLE001 - advisory, never load-bearing
            logger.debug("prompt builder: intent anchor read failed ({})", error)
        lines = ["## Current Todo List"]
        if anchor_text:
            lines.append(anchor_text)
            lines.append("")
        for todo in todos:
            icon = _TODO_ICONS.get(todo.get("status", ""), "○")
            tag_parts = [todo.get("category") or "quick"]
            delegation = todo.get("delegation")
            if delegation and delegation != "self":
                tag_parts.append(delegation)
            # DAG state lives in TaskFlow; only the flow/step pointer is shown.
            flow_id = todo.get("flow_id")
            step_id = todo.get("step_id")
            if flow_id:
                tag_parts.append(f"flow:{flow_id}")
            if step_id:
                tag_parts.append(step_id)
            tag = f"({', '.join(tag_parts)})"
            todo_id = todo.get("todo_id")
            id_prefix = f"#{todo_id} " if todo_id else ""
            content = todo.get("content", "")
            priority = todo.get("priority") or "medium"
            lines.append(f"- [{icon}] {id_prefix}{tag} {content} ({priority})")
            notes = str(todo.get("notes") or "").strip()
            if notes:
                lines.append(f"  notes: {notes[:300]}")
        # Deterrence notices: the continuation and transition barriers are enforced in code
        # (agent/core.py + service.update_todos); completion verification is recorded via the EvidenceLedger.
        lines.append(
            "Your todo list is tracked by the continuation system. "
            "Incomplete todos will trigger automatic continuation."
        )
        lines.append(
            "Completion is verified by the completion verification contract — "
            "unverified claims will be rejected."
        )
        return "\n".join(lines)
    except Exception as error:  # a broken block must not break the prompt
        logger.debug("prompt builder: todo block failed ({}); omitting it", error)
        return ""


def _build_plan_mode_block(session_id: str) -> str:
    """Plan-Then-Execute: the workflow reminder, or the approved plan reference.

    Rebuilt from live state on every call (never frozen), so entering or leaving
    plan mode takes effect on the next model call and a context compression
    cannot lose it. Fail-open: an unreadable register yields no block.
    """
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        status = state_register_mem.get_state(session_id, StateKey.PLAN_STATUS, None)
        if not isinstance(status, str):
            status = ""
        if not status:
            db_status = state_register_db.get_state(session_id, StateKey.PLAN_STATUS, None)
            status = db_status if isinstance(db_status, str) else ""
        if status in ("planning", "needs_replan"):
            replan = status == "needs_replan"
            header = (
                "## Plan Mode (Plan-Then-Execute) — RE-PLAN"
                if replan
                else "## Plan Mode (Plan-Then-Execute)"
            )
            extra = (
                "The approved plan no longer fits execution: revise it with what you have learned."
                if replan
                else ""
            )
            lines = [
                header,
                extra,
                "You are DESIGNING, not executing. Only read-only tools are "
                "available: `read_file`, `search_files`, `message_search`, "
                "`skill_list`, `skill_view`, `question` — plus `exit_plan_mode` to "
                "submit. Write tools (`write_file`, `patch_file`, `terminal`, "
                "`python_repl`) are refused until the user approves the plan.",
                "Work in four phases: (1) explore the relevant files and search "
                "the codebase; (2) design — weigh the options, pick one, note the "
                "risks; (3) write the plan (goal / scope with must-have & "
                "must-not / numbered steps, each with an acceptance criterion / "
                "verification strategy / risks); (4) call `exit_plan_mode` with "
                "the full plan.",
                "A turn in plan mode may ONLY end with a `question` or an `exit_plan_mode` call.",
            ]
            return "\n\n".join(line for line in lines if line)
        if status == "ready":
            path = state_register_mem.get_state(session_id, StateKey.PLAN_FILE_PATH, None)
            if not isinstance(path, str) or not path:
                path = state_register_db.get_state(session_id, StateKey.PLAN_FILE_PATH, None)
            if not isinstance(path, str) or not path:
                return ""
            return (
                "## Approved Plan\n\n"
                "A plan was approved for this session and is saved at "
                f"`{path}`. Execute it (re-read the file with `read_file` when its "
                "details are not in context). If execution shows the plan no "
                "longer fits, call `enter_plan_mode(replan=True)` before drifting "
                "from it."
            )
        return ""
    except Exception:  # noqa: BLE001 - a broken register must not break the prompt
        logger.debug("[prompt_builder] plan-mode block read failed", exc_info=True)
        return ""


def _build_project_dir_block(session_id: str) -> str:
    """Render the session's working directory. Returns "" only on failure.

    Reads the register directly (mem → durable mirror), like the workspace
    snapshot above: a blocking read on this path is pre-existing, and the block
    is what keeps the model from writing into the sherry checkout by accident
    when a session runs unbound.
    """
    try:
        from runtime.session.project_dir import current_project_dir, project_dir_source

        root = current_project_dir(session_id)
        source = project_dir_source(session_id)
        lines = [f"## Current Working Directory: `{root}`"]
        if source == "session":
            lines.append(
                "The user bound this session to that directory. All relative paths in "
                "file tools, terminal commands and path checks resolve against it, and "
                "paths outside it are rejected."
            )
        else:
            # source is "env" (process default configured) or "default" (nothing
            # configured): the session runs against a root the user did NOT pick
            # for it, so say so loudly — a silent fallback is how an agent ends
            # up working inside the sherry repository.
            lines.append(
                "**未绑定项目目录 (no project directory bound)**: this session has no explicit "
                f"project directory, so the process default (`{source}`) is in effect. "
                "Treat that root as read-only context unless the user asks otherwise, and "
                "mention it when you are about to write files there."
            )
        return "\n".join(lines)
    except Exception as error:  # a broken block must not break the prompt
        logger.debug("prompt builder: project-dir block failed ({}); omitting it", error)
        return ""


def _build_project_instructions_block(session_id: str) -> str:
    """Read the project's AGENTS.md (fallback CLAUDE.md) as live instructions.

    Only an EXPLICIT project directory contributes these files. When nothing is
    configured the effective root falls back to the sherry checkout; injecting
    the checkout's AGENTS.md would feed the agent its own developer guide as if
    it were the user's project rules (``project_dir_source == "default"``).
    A session binding or a process default (``SHERRY_PROJECT_DIR`` /
    ``sherry.jsonc``) still counts as a chosen project root.

    The file is user-owned project content, not sherry state: no directory is
    created here. Returns "" when the root is the fallback, or neither file
    exists / is empty.
    """
    try:
        from runtime.session.project_dir import current_project_dir, project_dir_source

        if project_dir_source(session_id) == "default":
            return ""
        root = Path(current_project_dir(session_id))
        for name in ("AGENTS.md", "CLAUDE.md"):
            path = root / name
            if not path.is_file():
                continue
            content = path.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                return content
    except Exception:
        logger.debug("prompt builder: project instructions read failed", exc_info=True)
    return ""


def _build_boulder_block(session_id: str) -> str:
    """Render the active/paused work pointer. Returns "" on none or any failure."""
    try:
        if not _BOULDER_PATH.exists():
            return ""
        with _BOULDER_PATH.open("r", encoding="utf-8") as handle:
            boulder = json.load(handle)
        if not isinstance(boulder, dict):
            return ""
        works = boulder.get("works")
        if not isinstance(works, dict):
            return ""
        active = works.get(boulder.get("active_work_id") or "")
        if not isinstance(active, dict) or active.get("status") not in _ACTIVE_WORK_STATUSES:
            # active_work_id stale or missing: fall back to any active/paused work.
            active = next(
                (
                    work
                    for work in works.values()
                    if isinstance(work, dict) and work.get("status") in _ACTIVE_WORK_STATUSES
                ),
                None,
            )
        if not isinstance(active, dict):
            return ""
        plan_ref = active.get("active_plan") or ""
        resolved_plan = resolve_plan_path(plan_ref, session_id)
        plan_display = str(resolved_plan) if resolved_plan is not None else (plan_ref or "?")
        remaining = sum(
            1
            for todo in _read_todos_sync(session_id)
            if todo.get("status") in ("pending", "in_progress")
        )
        return "\n".join(
            [
                "## Active Work",
                f"- Plan: {plan_display}",
                f"- Status: {active.get('status')}",
                f"- Remaining: {remaining} unchecked checkboxes",
            ]
        )
    except Exception as error:  # a broken block must not break the prompt
        logger.debug("prompt builder: boulder block failed ({}); omitting it", error)
        return ""


def _taskflow_ready_steps(steps: list[dict], status_of) -> list[dict]:
    """Steps whose dependencies are all done and that are not yet dispatched.

    ``ready`` is the DAG's own state for them; re-checking ``depends_on`` keeps
    a stale/hand-edited entry (or a blocked step whose deps just completed) from
    being advertised as parallelizable before the unlock pass runs.
    """
    by_id = {step.get("step_id"): step for step in steps}
    statuses = {step.get("step_id"): status_of(step) for step in steps}
    ready: list[dict] = []
    for step in steps:
        if status_of(step) != "ready" or step.get("child_session_key"):
            continue
        depends_on = step.get("depends_on") or []
        if all(by_id.get(dep) is not None and statuses.get(dep) == "done" for dep in depends_on):
            ready.append(step)
    return ready


def _taskflow_blocked_steps(steps: list[dict], status_of) -> list[dict]:
    """Steps the DAG (or a judge) stopped; both kinds are reported, only one acts."""
    return [step for step in steps if status_of(step) == "blocked"]


def _spawn_failed(step: dict) -> bool:
    """Whether this ready step's last dispatch attempt could not spawn a child."""
    return bool(str(step.get("last_spawn_error") or "").strip())


def auto_dispatch_waves_enabled() -> bool:
    """Whether the SYSTEM starts every ready step (both waves enabled).

    The board's "you must dispatch" wording is only correct when a ready step
    can actually wait unnoticed. With either wave disabled some ready steps are
    the model's to start, so the conservative fallback is the old wording.
    """
    from config.features import TASKFLOW_INFRA

    return bool(TASKFLOW_INFRA["auto_dispatch_initial_ready"]) and bool(
        TASKFLOW_INFRA["auto_dispatch_all_ready_on_resume"]
    )


def _ready_step_items(ready: list[dict]) -> str:
    """``s1(task), s2(task)`` — the board's compact step list."""
    return ", ".join(
        f"{step.get('step_id', '?')}({' '.join(str(step.get('task') or '').split())[:40]})"
        for step in ready
    )


def _blocked_needs_decision(step: dict, statuses: dict[str, str]) -> bool:
    """A blocked step the model must act on, not merely one waiting on the DAG.

    Dependency-blocked steps are the normal mid-run state of every downstream
    step; treating them as an attention signal would re-inject the board every
    turn. A recorded ``block_reason`` (CompletionJudge FAILED / a caller-declared
    blocked outcome) or blocked-with-no-dependencies is a real decision.
    """
    if str(step.get("block_reason") or "").strip():
        return True
    depends_on = step.get("depends_on") or []
    if not depends_on:
        return True
    if any(dep not in statuses for dep in depends_on):
        return True  # an unknown dependency can never unlock this step
    return all(statuses.get(dep) == "done" for dep in depends_on)


#: Attention levels, strongest first. The reminder catalogue shortens the board
#: cooldown on anything above ``auto_pending``.
_ATTENTION_NONE = "none"
_ATTENTION_AUTO_PENDING = "auto_pending"
_ATTENTION_MANUAL_REVIEW = "manual_review"
_ATTENTION_FAILED_SPAWN = "failed_spawn"
_ATTENTION_BLOCKED = "blocked"


def taskflow_attention(session_id: str) -> str:
    """The strongest outstanding TaskFlow signal for this session.

    * ``blocked`` — a step needs a model decision (replan / cancel / resolve);
    * ``failed_spawn`` — a step's auto-dispatch could not spawn, retry it;
    * ``manual_review`` — a READY ``auto: false`` step awaits main-agent
      review before an explicit dispatch;
    * ``auto_pending`` — ready work the next automatic wave will start (no
      action for the model);
    * ``none`` — nothing outstanding.

    The strongest signal wins across all active flows. Fail-open: any read
    failure reads as ``none`` so the caller keeps its normal cooldown.
    """
    try:
        provider = _resolve_provider("get_active_flows")
        if provider is None:
            return _ATTENTION_NONE
        strongest = _ATTENTION_NONE
        for flow in provider.get_active_flows(session_id):
            steps = (flow.get("state") or {}).get("steps") or []
            statuses = {step.get("step_id"): provider.step_status(step) for step in steps}
            for step in steps:
                status = provider.step_status(step)
                if status == "blocked" and _blocked_needs_decision(step, statuses):
                    return _ATTENTION_BLOCKED
            for step in _taskflow_ready_steps(steps, provider.step_status):
                if _spawn_failed(step):
                    strongest = _ATTENTION_FAILED_SPAWN
                elif not bool(step.get("auto", True)):
                    if strongest in (_ATTENTION_NONE, _ATTENTION_AUTO_PENDING):
                        strongest = _ATTENTION_MANUAL_REVIEW
                elif strongest == _ATTENTION_NONE:
                    strongest = _ATTENTION_AUTO_PENDING
        return strongest
    except Exception as error:  # a broken read must not break the reminder layer
        logger.debug("prompt builder: TaskFlow attention probe failed ({}); assuming none", error)
        return _ATTENTION_NONE


def has_undispatched_ready_steps(session_id: str) -> bool:
    """Whether a ready, not-yet-dispatched step exists (either kind)."""
    return taskflow_attention(session_id) in (
        _ATTENTION_AUTO_PENDING,
        _ATTENTION_MANUAL_REVIEW,
        _ATTENTION_FAILED_SPAWN,
    )


def _build_taskflow_block(session_id: str) -> str:
    """Render pending TaskFlows for this session. Returns "" on none or failure.

    Reads the session's non-terminal flows from the taskflow registry (the
    registry filters by session id in SQL) and injects a concise summary
    (max 3 flows) so the agent can proactively continue unfinished work on
    session start. Ready steps are named by kind: an auto-pending step needs
    nothing from the model, a manual-review checkpoint (``auto: false``) needs
    the model to inspect upstream results and dispatch it explicitly, a failed
    spawn is a retry call, and a blocked step carries its reason (plus the
    upstream it waits on, when that is the cause).
    """
    try:
        provider = _resolve_provider("get_active_flows")
        if provider is None:
            return ""

        mine = provider.get_active_flows(session_id)
        if not mine:
            return ""

        autodispatch = auto_dispatch_waves_enabled()
        lines = ["## Pending TaskFlows"]
        for flow in mine[:3]:  # max 3 flows
            state = flow.get("state") or {}
            steps = state.get("steps") or []
            counts = provider.steps_summary(steps)
            total = len(steps)
            done = counts.get("done", 0)
            desc = state.get("description", "")[:60]
            status = flow.get("status", "?")
            pause_reason = str(state.get("pause_reason") or "").strip()
            status_label = f"paused: {pause_reason}" if pause_reason else status

            ready = _taskflow_ready_steps(steps, provider.step_status)
            manual_ready = [step for step in ready if not bool(step.get("auto", True))]
            auto_ready = [step for step in ready if bool(step.get("auto", True))]
            blocked = _taskflow_blocked_steps(steps, provider.step_status)
            hints: list[str] = []
            if pause_reason:
                hints.append(
                    f"paused: {pause_reason} — decide taskflow(action='replan') "
                    "or taskflow(action='cancel')"
                )
            if blocked:
                hints.append(f"blocked: {len(blocked)}")
            if ready and not pause_reason:
                if manual_ready:
                    ids = ",".join(f"'{step.get('step_id', '?')}'" for step in manual_ready)
                    hints.append(
                        f"manual dispatch checkpoint: {_ready_step_items(manual_ready)} — "
                        f"review upstream results, then taskflow(action='dispatch', step_ids=[{ids}])"
                    )
                if auto_ready and autodispatch:
                    failed = [step for step in auto_ready if _spawn_failed(step)]
                    pending = [step for step in auto_ready if not _spawn_failed(step)]
                    if failed:
                        ids = ",".join(f"'{step.get('step_id', '?')}'" for step in failed)
                        hints.append(
                            f"dispatch failed: {_ready_step_items(failed)} — retry via "
                            f"taskflow(action='dispatch', step_ids=[{ids}])"
                        )
                    if pending:
                        hints.append(f"pending auto-dispatch: {len(pending)} step(s)")
                elif auto_ready:
                    hints.append(f"ready_to_dispatch: {_ready_step_items(auto_ready)}")
                    if len(auto_ready) > 1:
                        hints.append(
                            f"[{len(auto_ready)} steps ready — parallelize via taskflow_dispatch!]"
                        )
            elif not pause_reason:
                pending_steps = [s for s in steps if provider.step_status(s) != "done"]
                if pending_steps:
                    next_step = pending_steps[0]
                    next_id = next_step.get("step_id", "?")
                    next_task = " ".join(str(next_step.get("task") or "").split())[:40]
                    next_status = provider.step_status(next_step)
                    if next_status == "failed":
                        hints.append(
                            f'failed: {next_id} "{next_task}" ({next_status}) — '
                            "resume with corrected result or replan/update_steps"
                        )
                    else:
                        hints.append(f'next: {next_id} "{next_task}" ({next_status})')

            line = f'- [{status_label}] {flow["flow_id"]}: "{desc}" | {done}/{total} steps done'
            if hints:
                line += "".join(f" | {hint}" for hint in hints)
            lines.append(line)

            by_id = {step.get("step_id"): step for step in steps}
            statuses = {step.get("step_id"): provider.step_status(step) for step in steps}
            for step in blocked[:_BLOCKED_DETAILS_MAX]:
                step_id = step.get("step_id", "?")
                task = " ".join(str(step.get("task") or "").split())[:40]
                reason = " ".join(str(step.get("block_reason") or "").split())[:120]
                unmet = [
                    str(dep)
                    for dep in (step.get("depends_on") or [])
                    if by_id.get(dep) is None or statuses.get(dep) != "done"
                ]
                if unmet:
                    upstream = f"waiting on upstream: {', '.join(unmet)}"
                    reason = f"{reason} ({upstream})" if reason else upstream
                lines.append(f"  - blocked {step_id} ({task}) — {reason or 'no reason recorded'}")
            if len(blocked) > _BLOCKED_DETAILS_MAX:
                lines.append(f"  - blocked: +{len(blocked) - _BLOCKED_DETAILS_MAX} more")

        lines.append(
            "Use taskflow_inspect(action='summary') to inspect a flow. "
            "Continue only if the user has not asked to stop."
        )
        return "\n".join(lines)
    except Exception as error:  # a broken block must not break the prompt
        logger.debug("prompt builder: taskflow block failed ({}); omitting it", error)
        return ""


def _build_continuity_block(session_id: str) -> str:
    """Render the last session's end state for cross-session continuity.

    Injects the previous session's tail AI reply + related TaskFlow ids so the
    agent can proactively continue unfinished work on session start. Returns ""
    on none or any failure (fail-open).
    """
    try:
        provider = _resolve_provider("build_continuity_prompt")
        return provider.build_continuity_prompt(session_id) if provider is not None else ""
    except Exception as error:  # a broken block must not break the prompt
        logger.debug("prompt builder: continuity block failed ({}); omitting it", error)
        return ""


def _read_text(path: Path) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8")
    if len(text) > MAX_FILE_CHARS:
        return text[:MAX_FILE_CHARS] + "\n...[truncated]"
    return text


_WORKSPACE_STATE_KEY = "workspace"


def _skills_suppressed(session_id: str | None) -> bool:
    """Whether this session drops the skills index from the prompt (eval-only).

    ``SHERRY_EVAL_SLIM_PROMPT`` writes ``StateKey.WORKSPACE_SKIP_SKILLS`` when an
    external benchmark binds its session, so a benchmark run does not pay for
    skill descriptions the task never uses. Read mem-first with the durable
    mirror, like the other prompt switches; fail-open (a broken read keeps the
    skills, the product behaviour).
    """
    if not session_id:
        return False
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        value = state_register_mem.get_state(session_id, StateKey.WORKSPACE_SKIP_SKILLS, None)
        if value is None:
            value = state_register_db.get_state(session_id, StateKey.WORKSPACE_SKIP_SKILLS, None)
        return bool(value)
    except Exception:  # noqa: BLE001 - an optional switch must never break the prompt
        logger.debug("prompt builder: skip-skills flag read failed", exc_info=True)
        return False


def _read_static_files(selected_file_names: list[str] | None) -> list[str]:
    """Read the static workspace files into a list of text blocks.

    Used for caching under ``state_register_db`` key ``workspace``. Dynamic
    content (memory_store) is intentionally excluded so it stays fresh.
    """
    # Lazy-ensure the persona system files exist before reading them. Only the
    # missing ones are copied in from the language template directory; existing
    # user-authored files are never overwritten.
    ensure_workspace_system_files()
    if selected_file_names is not None:
        return [_read_text(WORKSPACE_DIR / f) for f in selected_file_names]
    return [_read_text(WORKSPACE_DIR / f) for f in ALL_SYSTEM_FILE_NAMES]


def build_system_prompt(
    selected_file_names: list[str] | None = None,
    selected_skill_names: list[str] | None = None,
    session_id: str | None = None,
) -> str:
    """Assemble the system prompt from persona files, memory, live blocks and skills."""
    # --- Skill block ---------------------------------------------------
    # Compose the skill prompt from the selected skills (or all of them when
    # None). caller_scope="main": the main agent sees every skill except those
    # frontmatter-scoped "subagent_only".
    #
    # The session's own selection (preset skills tab → AGENT_CONFIG["skills"]) is the
    # second source, and it is EXACT: a session that unchecked everything gets an
    # empty index, not every skill back. An explicit argument outranks it (the
    # caller knows best), and `None` on both sides keeps today's behaviour.
    # Eval-only slim prompt: a benchmark session asks for no skill index at all
    # (the tools' own schemas describe the work), which also drops the usage
    # block that would point at skills the prompt no longer lists.
    suppress_skills = _skills_suppressed(session_id)
    skill_paths: str = ""
    if not suppress_skills:
        selection = selected_skill_names
        if selection is None and session_id:
            from runtime.session.agent_config_view import session_skill_names

            selection = session_skill_names(session_id)
        if selection is not None:
            # The media chain (image/audio/video → text, text → image) is REQUIRED:
            # a session config may not drop it, and a register value written before
            # the rule existed cannot either — same guard as the required tools.
            from skills.loader import REQUIRED_SKILLS

            selection = sorted(set(selection) | REQUIRED_SKILLS)
        skill_paths = get_skills_text(selection, caller_scope="main", exact=selection is not None)

    # --- Workspace persona block --------------------------------------
    # Why the workspace snapshot is frozen per session:
    # The persona (from workspace static files) is fixed when a session starts, so
    # mid-conversation edits to those files must NOT alter an in-flight session's
    # identity. Freezing the snapshot per session_id keeps the persona consistent
    # for the whole conversation, while a brand-new session reads the latest files.
    if session_id:
        from runtime import state_register_db

        # Try to load this session's previously frozen snapshot.
        # `get_state` may return anything (Any); only trust a real list.
        raw = cast("object", state_register_db.get_state(session_id, _WORKSPACE_STATE_KEY, None))
        if isinstance(raw, list):
            # Cache hit: reuse the frozen snapshot, but COPY it so the later
            # memory append does not mutate the cached value (which would leak
            # memory into the snapshot and duplicate it on the next call).
            file_paths = list(cast("list[str]", raw))
        else:
            # Cache miss: this is the first build for the session, so snapshot
            # the static files ONCE and persist them. Store the original list
            # untouched; we only append memory to a working copy afterwards.
            snapshot = _read_static_files(selected_file_names)
            _ = state_register_db.set_state(session_id, _WORKSPACE_STATE_KEY, snapshot)
            file_paths = list(snapshot)
    else:
        # No session -> no caching. Always re-read the current file contents.
        file_paths = _read_static_files(selected_file_names)

    # --- Dynamic memory block -----------------------------------------
    # Two presentation modes, selected by the semantic-recall switch:
    #   full  — the frozen snapshot (default; prefix-cache friendly);
    #   index — counts + latest previews, with the full entries fetched on
    #           demand by memory(action="recall"/"read").
    # Only appended when the caller did not filter to explicit files.
    if selected_file_names is None:
        provider = _resolve_provider("format_memory_for_system_prompt")
        if provider is not None:
            semantic = bool(getattr(provider, "memory_semantic_recall_enabled", lambda: False)())
            index_formatter = getattr(provider, "format_memory_index_for_system_prompt", None)
            if semantic and index_formatter is not None:
                blocks = (
                    index_formatter("memory"),
                    index_formatter("user"),
                    index_formatter("facts"),
                )
            else:
                blocks = (
                    provider.format_memory_for_system_prompt("memory"),
                    provider.format_memory_for_system_prompt("user"),
                    provider.format_memory_for_system_prompt("facts"),
                )
            file_paths.extend(content for content in blocks if content)

    # --- Assembling the final prompt ----------------------------------
    # STABLE content only: persona files + memory + the skills index. The live
    # views (plan mode, working directory, todo list, boulder, TaskFlow board,
    # continuity, knowledge index) are NOT built here any more — they change
    # every turn, and a system prompt whose first tokens change invalidates the
    # provider's prefix cache for everything after it (persona included).
    # ``DynamicReminderMiddleware`` injects them as ``<system-reminder>``
    # messages from live state on each turn's first model call; each live view
    # keeps its builder above (``_build_todo_block`` etc.) — only the delivery
    # changed. This prompt is therefore safe to CACHE per session, which is
    # exactly what ``system_prompt_injection`` does.
    parts = [*file_paths]
    if not suppress_skills:
        parts.extend([skill_paths, SKILL_REFERENCE_BLOCK])
    parts.append(FILE_REFERENCE_BLOCK)
    parts.append(EDIT_TOOL_BLOCK)

    # --- Expert-team host block (opt-in) --------------------------------
    # A session bound to an expert team carries its coordination persona in
    # TEAM_HOST_PROMPT. It rides in the CACHED half of the prompt (stable for
    # the session), appended AFTER the persona files so it reads as a role
    # overlay. Mode 1 sessions have no such key -> this is a no-op, byte for
    # byte. Fail-open: a register failure never breaks the prompt.
    team_block = _build_team_host_block(session_id)
    if team_block:
        parts.append(team_block)

    # Join with blank-line separators, skipping any empty parts.
    return "\n\n".join(p for p in parts if p)


def _build_team_host_block(session_id: str | None) -> str:
    """Render the opt-in expert-team host persona for *session_id* (or "")."""
    if not session_id:
        return ""
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        prompt = state_register_mem.get_state(session_id, StateKey.TEAM_HOST_PROMPT, None)
        if not isinstance(prompt, str) or not prompt.strip():
            prompt = state_register_db.get_state(session_id, StateKey.TEAM_HOST_PROMPT, None)
        if not isinstance(prompt, str) or not prompt.strip():
            return ""
        return f"## Expert Team Host\n\n{prompt.strip()}"
    except Exception as error:  # noqa: BLE001 - advisory, never load-bearing
        logger.debug("prompt builder: team host block failed ({}); omitting it", error)
        return ""
