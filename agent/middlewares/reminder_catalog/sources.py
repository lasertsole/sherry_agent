"""Default reminder sources: the live views that used to sit in the system prompt.

Each builder is one of ``workspace.prompt_builder``'s dynamic block builders —
unchanged, so the rendered text is exactly what the prompt used to carry. What
changed is WHERE it lands: a ``<system-reminder>`` in the transcript (refreshed
every turn from live state) instead of a system-prompt block (frozen in the
prompt cache until the next rebuild).

Budgets and priorities follow the catalogue plan: a live view that a turn may
starve for is cheap and low-priority (knowledge index), one the agent is
actively steering by is expensive and high (todo list, plan mode).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage

from config.features import LSP, TASKFLOW_INFRA
from config.path import resolve_default_project_dir

from workspace.prompt_builder import (
    _ATTENTION_AUTO_PENDING,
    _ATTENTION_BLOCKED,
    _ATTENTION_FAILED_SPAWN,
    _ATTENTION_MANUAL_REVIEW,
    _build_boulder_block,
    _build_continuity_block,
    _build_plan_mode_block,
    _build_project_dir_block,
    _build_project_instructions_block,
    _build_taskflow_block,
    _build_todo_block,
    _read_todos_sync,
    auto_dispatch_waves_enabled,
    taskflow_attention,
)

from .core import ReminderChannel, ReminderSource, always_active, register

__all__ = ["register_default_sources"]


def _as_builder(builder: Any) -> Any:
    """Adapt a ``(session_id) -> str`` block builder to the source signature."""

    def _source_builder(session_id: str, _state: Mapping[str, Any]) -> str | None:
        text = builder(session_id)
        return text or None

    return _source_builder


#: English weekday names, independent of the process locale (``strftime("%A")``
#: follows the C locale and can return a localized name).
_WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def _local_time_builder(_session_id: str, _state: Mapping[str, Any]) -> str:
    """One English, local-time line with date, weekday, seconds and UTC offset."""
    now = datetime.now().astimezone()
    offset = now.strftime("%z")
    offset_fmt = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else offset or "+00:00"
    zone = now.tzname() or "local"
    return (
        f"Current local time: {now.strftime('%Y-%m-%d %H:%M:%S')} "
        f"({_WEEKDAYS[now.weekday()]}) ({zone}, UTC{offset_fmt})"
    )


def _last_user_text(state: Mapping[str, Any]) -> str:
    """The current turn's user request, excluding injected carriers."""
    messages = state.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if not isinstance(message, HumanMessage):
            continue
        meta = getattr(message, "metadata", None) or {}
        if isinstance(meta, dict) and meta.get("internal"):
            continue
        content = message.content
        text = content if isinstance(content, str) else str(content)
        text = text.strip()
        if text.startswith("[SYSTEM DIRECTIVE") or text.startswith("<system-reminder"):
            continue
        return text[:2000]
    return ""


async def _memory_recall_builder(session_id: str, state: Mapping[str, Any]) -> str | None:
    """Per-turn semantic recall, only while the switch is on and a query exists."""
    from agent.tools.memory import memory_store

    if not memory_store.semantic_recall_enabled:
        return None
    query = _last_user_text(state)
    if not query:
        return None
    try:
        from context_engine.store.memory_recall import semantic_recall

        entries = await semantic_recall(
            query,
            limit=memory_store.semantic_recall_top_k,
            char_budget=memory_store.semantic_recall_char_budget,
            session_id=session_id,
            repo=memory_store.repo,
        )
    except Exception:  # noqa: BLE001 - recall is advisory, never load-bearing
        return None
    if not entries:
        return None
    lines = [
        "[MEMORY RECALL — entries relevant to the current request. "
        "Full entries remain available via memory(action='read').]"
    ]
    for entry in entries:
        tags = str(entry.get("target") or "memory")
        if entry.get("stale"):
            tags += ", stale"
        lines.append(
            f"- ({tags}, id {entry.get('id')}, used {entry.get('usage_count', 0)}x, "
            f"score {entry.get('score', 0):.3f}) {entry.get('content', '')}"
        )
    return "\n".join(lines)


def _relative_label(path: str, root: Path) -> str:
    try:
        return str(Path(path).relative_to(root))
    except (OSError, ValueError):
        return path


def _lsp_diagnostics_builder(session_id: str, _state: Mapping[str, Any]) -> str | None:
    """Errors the language server published for this session's edited files.

    Delivery is one-shot per diagnostic generation: the registry marks the
    files delivered once they ride a reminder, and a later publish (another
    edit) makes them eligible again. Only error severity is injected — warnings
    would turn every turn into a lint report.
    """
    from agent.tools.code_intel.lsp.diagnostics import (
        mark_delivered,
        undelivered_errors,
    )
    from agent.tools.pub_base import session_workspace_root

    root = session_workspace_root(session_id) or resolve_default_project_dir()
    entries = undelivered_errors(
        session_id,
        Path(root),
        max_files=max(1, int(LSP["lsp_diagnostics_inject_max_files"])),
        max_errors=max(1, int(LSP["lsp_diagnostics_inject_max_errors"])),
    )
    if not entries:
        return None
    lines = [
        "[LSP DIAGNOSTICS — the language server reported ERRORS in files edited this "
        "session. Fix them (or explain why they are expected) before finishing.]"
    ]
    for path, diagnostics in entries:
        label = _relative_label(path, Path(root))
        for diagnostic in diagnostics:
            rng = diagnostic.get("range") or {}
            line = int(rng.get("start_line", 1) or 1)
            column = int(rng.get("start_character", 1) or 1)
            source = str(diagnostic.get("source") or "").strip()
            code = str(diagnostic.get("code") or "").strip()
            tag = f" [{source}{':' + code if code else ''}]" if source else ""
            lines.append(f"- {label}:{line}:{column} {diagnostic.get('message', '')}{tag}")
    mark_delivered(session_id, [path for path, _diagnostics in entries])
    return "\n".join(lines)


# ── is_active predicates ────────────────────────────────────────────────────
# A predicate answers "does this source still steer the agent this turn?". It
# runs BEFORE the builder (cheap gate). Fail-open: any read error means "active"
# so a broken predicate never silently suppresses a reminder; the builder still
# decides the actual content.


def _todo_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        todos = _read_todos_sync(session_id)
        return any(todo.get("status") not in {"completed", "cancelled"} for todo in todos)
    except Exception:  # noqa: BLE001 - fail-open
        return True


def _taskflow_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        from workspace.prompt_builder import _resolve_provider

        provider = _resolve_provider("get_active_flows")
        return bool(provider and provider.get_active_flows(session_id))
    except Exception:  # noqa: BLE001 - fail-open
        return True


def _boulder_active(_session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        from workspace.prompt_builder import _BOULDER_PATH, _ACTIVE_WORK_STATUSES

        if not _BOULDER_PATH.exists():
            return False
        import json

        boulder = json.loads(_BOULDER_PATH.read_text(encoding="utf-8"))
        works = boulder.get("works") if isinstance(boulder, dict) else None
        if not isinstance(works, dict):
            return False
        return any(
            isinstance(w, dict) and w.get("status") in _ACTIVE_WORK_STATUSES for w in works.values()
        )
    except Exception:  # noqa: BLE001 - fail-open
        return True


def _plan_mode_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        status = state_register_mem.get_state(session_id, StateKey.PLAN_STATUS, None)
        if not isinstance(status, str) or not status:
            status = state_register_db.get_state(session_id, StateKey.PLAN_STATUS, None)
        return isinstance(status, str) and bool(status)
    except Exception:  # noqa: BLE001 - fail-open
        return True


def _project_dir_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        from runtime.session.project_dir import project_dir_source

        return project_dir_source(session_id) == "session"
    except Exception:  # noqa: BLE001 - fail-open
        return True


def _worktree_drift_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        from agent.middlewares.worktree_drift import worktree_drift

        return worktree_drift(session_id) is not None
    except Exception:  # noqa: BLE001 - fail-open
        return False  # advisory source: no drift when the detector is unavailable


def _skill_notice_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        from runtime.session.skill_notice import pending_skill_notice

        return bool(pending_skill_notice(session_id))
    except Exception:  # noqa: BLE001 - a notice is advisory
        return False


def _skill_notice_builder(session_id: str, _state: Mapping[str, Any]) -> str | None:
    """Announce skills the plan-completion review just produced or updated.

    The session system prompt is cached for the provider prefix cache, so a new
    ``skills/auto`` entry cannot enter its ``<available_skills>`` index this
    turn. This one-shot reminder closes that gap: it names the skill(s), points
    at ``skill_view``, and asks for ``skill_manage`` when the user says the
    finished task missed the mark or needs adjusting.
    """
    from runtime.session.skill_notice import pop_skill_notice

    names = pop_skill_notice(session_id)
    if not names:
        return None
    listed = ", ".join(f"`{name}`" for name in names)
    if len(names) == 1:
        lead = f"A reusable skill was just extracted from the completed task: {listed}."
        target = "that skill"
    else:
        lead = f"Reusable skills were just extracted from the completed task: {listed}."
        target = "those skills"
    return (
        f"[NEW SKILL] {lead} Review it with the skill_view tool. "
        f"If the user says the completed task did not meet their requirements, or asks "
        f"for adjustments, update {target} with skill_manage so it stays in sync."
    )


# ── background tasks ────────────────────────────────────────────────────────
# Non-TaskFlow background work (a bare sessions_spawn or a backgrounded shell)
# survives a compaction only as a live registry row. Without this source the
# post-compaction model can no longer see the in-flight work and re-launches it.
# TaskFlow-bound spawns are already covered by ``taskflow_status``; completed
# results arrive as HumanMessage carriers and are kept by the summarizer, so
# only RUNNING/PENDING rows need a reminder.
#
# One extra case: a run terminated by THIS boot's registry restore still has a
# completion in flight (or stranded in the steering queue). Its result is not a
# HumanMessage carrier yet, so nothing tells the post-restart parent the work
# already ran — it may re-spawn a duplicate. One aggregated hint closes that
# gap. It is deliberately NOT auto-resume: no registry mutation, no new task.


def _restart_undelivered_runs(session_id: str) -> list[Any]:
    """Runs killed by this boot's restore whose completion has not been delivered.

    ``ended_reason == "process_restarted"`` is stamped ONLY in
    ``restore_runs_from_disk()``, so any such row still in memory belongs to the
    current boot — no wall-clock recency check is needed. We further require a
    PENDING delivery: once the announce flow marks it DELIVERED the parent
    already has the completion carrier in its transcript, and repeating it here
    would duplicate that message. Suppressed deliveries are excluded too: the
    sweeper will never announce them, so there is no result to point at.

    TaskFlow-bound runs (``flow_id`` / ``step_id`` stamped) are excluded: this
    source is documented as non-TaskFlow, and ``taskflow_status`` owns those
    steps. Their announce already auto-resumes the flow with a failure outcome;
    telling the parent to "re-spawn" would bypass that evidence chain.
    """
    from agent.tools.subagent.registry.queries import list_runs_for_requester
    from agent.tools.subagent.spawn.privilege import resolve_caller_session_key
    from agent.tools.subagent.types.registry import DeliveryStatus, ExecutionStatus

    key = resolve_caller_session_key(session_id)
    return [
        run
        for run in list_runs_for_requester(key)
        if run.execution.status == ExecutionStatus.TERMINAL
        and run.ended_reason == "process_restarted"
        and run.delivery.status == DeliveryStatus.PENDING
        and not run.suppress_announce_reason
        and not run.suppress_completion_delivery
        and not run.flow_id
        and not run.step_id
    ]


def _running_background_tasks(session_id: str) -> list[str]:
    """Render this session's live background work as reminder lines.

    Both registries are process-local and fail-open: a read error is advisory
    and must never break the reminder layer. The caller (catalog core) also
    guards the builder, so returning None on error is enough.
    """
    from agent.tools.subagent.registry.queries import list_runs_for_requester
    from agent.tools.subagent.spawn.privilege import resolve_caller_session_key
    from agent.tools.subagent.types.registry import ExecutionStatus
    from agent.tools.terminal.bg_registry import background_registry

    lines: list[str] = []
    # From the main agent's point of view the requester key is this session.
    key = resolve_caller_session_key(session_id)
    runs = [
        run
        for run in list_runs_for_requester(key)
        if run.execution.status in (ExecutionStatus.RUNNING, ExecutionStatus.PENDING)
    ]
    for run in runs[:8]:
        label = run.task_name or run.run_id
        lines.append(
            f'Background agent "{label}" ({run.run_id}) still running. '
            "Do NOT spawn a duplicate; you will be notified on completion."
        )
    for task in background_registry.list_session(session_id):
        if task.status != "running":
            continue
        # one line, sanitised like ZCode's oneLine: no embedded newlines.
        command = (task.command or "")[:120].replace("\r", " ").replace("\n", " ")
        lines.append(
            f"Background shell {task.task_id} still running ({command}). "
            f'Do not restart; use terminal_bg(action="kill", task_id="{task.task_id}") first.'
        )
    if len(lines) > 10:
        lines = lines[:10] + [f"... and {len(lines) - 10} more"]
    # Restart hint LAST, after the live warnings: the catalog's 1000-char cap
    # truncates the tail, so budget pressure clips this advisory line instead
    # of the load-bearing "still running / do not duplicate" warnings. Emitted
    # only while the completion is undelivered (see _restart_undelivered_runs),
    # keeping it disjoint from the HumanMessage carrier the announce injects.
    restarted = _restart_undelivered_runs(session_id)
    if restarted:
        lines.append(
            f"NOTE: {len(restarted)} background agent(s) were terminated by a process "
            "restart; a result may still be queued — check for that result to avoid "
            "duplicate work."
        )
    return lines


def _background_tasks_builder(session_id: str, _state: Mapping[str, Any]) -> str | None:
    try:
        lines = _running_background_tasks(session_id)
    except Exception:  # noqa: BLE001 - advisory view, never load-bearing
        return None
    return "\n".join(lines) if lines else None


def _background_tasks_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    try:
        from agent.tools.subagent.registry.queries import count_active_runs_for_session
        from agent.tools.subagent.spawn.privilege import resolve_caller_session_key
        from agent.tools.terminal.bg_registry import background_registry

        key = resolve_caller_session_key(session_id)
        return (
            count_active_runs_for_session(key) > 0
            or background_registry.running_count(session_id) > 0
            # An undelivered restart-terminated run has no live task to count;
            # without this clause the builder would never get to run.
            or bool(_restart_undelivered_runs(session_id))
        )
    except Exception:  # noqa: BLE001 - fail-open, same as the other live views
        return True


#: The board's normal throttle when nothing needs a model decision.
_TASKFLOW_IDLE_COOLDOWN = 5


def _taskflow_cooldown(session_id: str, _state: Mapping[str, Any]) -> int:
    """Shorten the board cooldown only while the model owes a TaskFlow action.

    A BLOCKED step needs a decision (retry via dispatch once its task is
    rewritten, replan, or cancel), a failed-spawn step needs a retry call, and
    a manual-review checkpoint (``auto: false``) waits for the model's review +
    dispatch, so all re-show the board every
    ``taskflow_reminder_cooldown_when_ready`` turns. Ordinary ready work does
    not: with both auto-dispatch waves on, the next wave starts it without the
    model. When a wave is disabled, ready work IS the model's to start and the
    old short cooldown returns. ``only_if_changed`` still suppresses a
    byte-identical board, so this changes WHEN a changed board is eligible, not
    whether duplicates are repeated.
    """
    attention = taskflow_attention(session_id)
    if attention in (
        _ATTENTION_BLOCKED,
        _ATTENTION_FAILED_SPAWN,
        _ATTENTION_MANUAL_REVIEW,
    ):
        return int(TASKFLOW_INFRA["taskflow_reminder_cooldown_when_ready"])
    if attention == _ATTENTION_AUTO_PENDING and not auto_dispatch_waves_enabled():
        return int(TASKFLOW_INFRA["taskflow_reminder_cooldown_when_ready"])
    return _TASKFLOW_IDLE_COOLDOWN


def _taskflow_stall_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    """True when any of this session's flows carries a structural-deadlock pause."""
    try:
        from agent.tools.taskflow.registry.store_sqlite import get_active_flows_sync

        return any(
            isinstance(f.get("state"), dict) and f["state"].get("pause_reason")
            for f in get_active_flows_sync(session_id)
        )
    except Exception:  # noqa: BLE001 - advisory source, fail closed on read error
        return False


def _build_taskflow_stall_block(session_id: str) -> str:
    """Surface paused flows as a model-visible reminder, with the decision exits.

    Scope boundary: ``taskflow_status`` renders the board (blocked steps and
    their reasons). This source only says "the flow is parked awaiting YOUR
    decision" — it never repeats the step detail, so the two do not duplicate.
    """
    try:
        from agent.tools.taskflow.registry.store_sqlite import get_active_flows_sync

        flows = get_active_flows_sync(session_id)
    except Exception:  # noqa: BLE001 - advisory read
        return ""
    lines: list[str] = []
    for flow in flows:
        state = flow.get("state")
        if not isinstance(state, dict) or not state.get("pause_reason"):
            continue
        reason = str(state["pause_reason"])
        lines.append(
            f"- {flow.get('flow_id', '?')}: paused ({reason}); no step can advance. "
            "Decide: taskflow(action='replan') to replace remaining steps, or "
            "taskflow(action='cancel') to stop the flow."
        )
    if not lines:
        return ""
    return "## Paused TaskFlows — agent decision required\n" + "\n".join(lines[:3])


def register_default_sources() -> None:
    """Register the live views, semantic recall and the local clock (idempotent)."""
    register(
        ReminderSource(
            source_id="plan_mode_block",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_plan_mode_block),
            is_active=_plan_mode_active,
            budget_chars=2000,
            priority=85,
            only_if_changed=True,
        )
    )
    register(
        ReminderSource(
            source_id="todo_block",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_todo_block),
            is_active=_todo_active,
            budget_chars=1500,
            priority=80,
            # The todo list is the agent's working plan: never throttled, and
            # re-sent whenever it changed (a stable list is not repeated).
            only_if_changed=True,
        )
    )
    register(
        ReminderSource(
            source_id="taskflow_status",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_taskflow_block),
            is_active=_taskflow_active,
            budget_chars=2000,
            priority=75,
            # A steered board is worth a nudge, but not every single turn: at
            # most once per 5 turns, and only when it actually moved. The
            # cooldown shortens to 1 while a ready step awaits dispatch (see
            # _taskflow_cooldown); once work is in flight it returns to 5.
            cooldown_turns=_taskflow_cooldown,
            only_if_changed=True,
        )
    )
    # A structurally deadlocked flow is parked awaiting an agent decision. It
    # must stay visible on EVERY turn until resolved: only_if_changed=False is
    # deliberate — cooldown=1 with the change-gate on would suppress an
    # unchanged stall forever. Scope differs from taskflow_status: that board
    # shows blocked steps; this one only asks for the decision.
    register(
        ReminderSource(
            source_id="taskflow_stall",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_taskflow_stall_block),
            is_active=_taskflow_stall_active,
            budget_chars=600,
            priority=90,
            cooldown_turns=1,
            only_if_changed=False,
            transient=True,
        )
    )
    # Non-TaskFlow background work: only the live registries know it is still
    # running, and a compaction wipes the old reminder. Above taskflow_status
    # because a duplicate spawn is a wasted child, not just a stale board.
    register(
        ReminderSource(
            source_id="background_tasks",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_background_tasks_builder,
            is_active=_background_tasks_active,
            budget_chars=1000,
            priority=85,
            cooldown_turns=0,
            only_if_changed=True,
            compress_exclude=True,
        )
    )
    register(
        ReminderSource(
            source_id="boulder_status",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_boulder_block),
            is_active=_boulder_active,
            budget_chars=1000,
            priority=70,
            cooldown_turns=5,
            only_if_changed=True,
        )
    )
    register(
        ReminderSource(
            source_id="continuity_context",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_continuity_block),
            is_active=always_active,
            budget_chars=1000,
            priority=65,
            only_if_changed=True,
            # Cross-turn continuity is still useful after a compaction; the
            # other live views are re-derived and should not reach the summary.
            compress_exclude=False,
        )
    )
    register(
        ReminderSource(
            source_id="project_dir_notice",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_project_dir_block),
            is_active=_project_dir_active,
            budget_chars=500,
            priority=60,
            only_if_changed=True,
        )
    )
    register(
        ReminderSource(
            source_id="project_instructions",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_project_instructions_block),
            is_active=always_active,
            budget_chars=8000,
            priority=62,
            only_if_changed=True,
            # 8 k of semi-stable AGENTS.md content: inject it on the turn it
            # changed (directory switch / first turn / post-compaction) and skip
            # it on later turns via only_if_changed. The old copy stays in the
            # transcript (removing it would invalidate the prompt-cache prefix)
            # until a compaction.
            transient=True,
        )
    )
    # Language-server errors on files edited THIS session (edit sync publishes
    # them; the registry delivers each generation once). Above the TaskFlow
    # board: a compile error is more immediate than a planning nudge.
    register(
        ReminderSource(
            source_id="lsp_diagnostics",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_lsp_diagnostics_builder,
            is_active=always_active,
            budget_chars=3000,
            priority=84,
            transient=True,
        )
    )
    # Semantic recall sits ABOVE plan mode: when the switch is on, the entries
    # relevant to the current request outrank the static live views. The
    # builder is async (embedding + reranker); the sync path skips it.
    register(
        ReminderSource(
            source_id="memory_recall",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_memory_recall_builder,
            is_active=always_active,
            budget_chars=4000,
            priority=88,
            cooldown_turns=3,
        )
    )
    # A skill the plan-completion review just produced/updated: one-shot, the
    # builder consumes the pending notice. High priority — it is the only path
    # that makes the new skill's existence visible in this session (the cached
    # system prompt cannot carry it).
    register(
        ReminderSource(
            source_id="skill_review_notice",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_skill_notice_builder,
            is_active=_skill_notice_active,
            budget_chars=800,
            priority=95,
            cooldown_turns=0,
            transient=True,
        )
    )
    # Local wall-clock time: always injected, always last in the budget order.
    # ``transient`` keeps it out of compression snapshots only; it is never
    # stripped from the transcript (that would invalidate the prompt-cache
    # prefix), so one tiny line per turn accumulates until a compaction.
    register(
        ReminderSource(
            source_id="current_time",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_local_time_builder,
            is_active=always_active,
            budget_chars=120,
            priority=10,
            transient=True,
        )
    )


async def _worktree_drift_builder(session_id: str, _state: Mapping[str, Any]) -> str | None:
    """Warn a worktree-backed agent that its base is behind the latest snapshot."""
    import asyncio

    from agent.middlewares.worktree_drift import format_worktree_drift, worktree_drift

    drift = await asyncio.to_thread(worktree_drift, session_id)
    if drift is None:
        return None
    return format_worktree_drift(drift)


# Worktree drift (async builder): only a session actually running in a stale
# worktree pays for the git check (the is_active predicate does the same check
# first — both are fail-open). Cooldown 5 user turns, content-change gated.
register(
    ReminderSource(
        source_id="worktree_drift",
        channel=ReminderChannel.CURRENT_TURN,
        builder=_worktree_drift_builder,
        is_active=_worktree_drift_active,
        budget_chars=1500,
        priority=78,
        cooldown_turns=5,
        only_if_changed=True,
    )
)
