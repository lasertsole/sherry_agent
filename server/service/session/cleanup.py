"""Session purge orchestration — every store a cleared session touches.

Lives in the service layer, not in ``server/DAO``: the purge spans the context
engine, the checkpointer, the planning stores, the plan-knowledge directories
and the runtime state registers, so a DAO (whose contract is pure data access
to its own store) was the wrong owner.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from loguru import logger
from pub.func.validator import is_safe_session_id

from config import SESSIONS_DIR
from runtime import clear_all_register_sessions
from agent.checkpointer.async_sqlite_checkpointer import delete_thread_history


def _session_folder(session_id: str) -> str:
    return (Path(SESSIONS_DIR) / session_id).as_posix()


async def purge_session(session_id: str) -> None:
    """Purge a session and its whole sub-agent descendant tree.

    Continuity is saved for the MAIN session first, then its transcript is
    snapshotted and a detached two-wave memory review is scheduled; the
    descendant registry rows/checkpoints/session data and the main session's own
    stores are removed immediately afterwards. The salvage is best-effort and
    never delays the delete beyond its short snapshot.
    """
    if not is_safe_session_id(session_id):
        raise ValueError(f"invalid session_id: {session_id!r}")
    try:
        from context_engine.session_continuity import auto_save_on_session_end

        await auto_save_on_session_end(session_id)
    except Exception:  # non-critical: must not block session cleanup
        logger.debug(
            "session continuity save failed on session end (continuing): session_id={}",
            session_id,
            exc_info=True,
        )
    # Snapshot the MAIN session and schedule the detached two-wave memory review
    # BEFORE any destructive step. The snapshot is bounded; the model work runs
    # in the background, so deletion still returns immediately. Fail-open: a
    # broken/timed-out snapshot must never keep the session alive.
    try:
        from agent.middlewares.summarization.background_reviews import salvage_session_memory

        await salvage_session_memory(session_id)
    except Exception:  # noqa: BLE001 - deletion owns the transaction
        logger.warning(
            "session-end memory salvage failed to schedule (continuing): session_id={}",
            session_id,
            exc_info=True,
        )
    try:
        await purge_subagent_subtree_for_session(session_id)
    except Exception as e:  # a broken child tree must not keep the main session
        logger.warning(f"Failed to purge the subagent subtree for {session_id}: {e}")
    # Side chats are ephemeral children: deleting their parent deletes them,
    # including their checkpoint/history/runtime state. Fail-open per child.
    try:
        from server.service.side_chat_service import purge_side_chat_children

        await purge_side_chat_children(session_id)
    except Exception as e:  # noqa: BLE001 - a broken child link must not keep the parent
        logger.warning(f"Failed to purge side-chat children for {session_id}: {e}")
    await purge_session_data(session_id)


async def _purge_session_db_stores(session_id: str) -> None:
    """Fail-open deletes across checkpointer, mes_memory, input queue, planning and guard stores."""
    # (0) sqlite checkpointer — checkpoints + writes for this thread. FIRST on
    # purpose: the purge spans several independent stores and cannot be atomic, so
    # the surviving half decides whether a retry can finish the job. A leftover
    # checkpoint whose message rows are gone is invisible (nothing lists it) and
    # never re-purged; a leftover message row whose checkpoint is gone is still
    # listed, so the next attempt deletes it. Guarded like every other step: a
    # SQLITE_BUSY here used to abort the whole purge AFTER mes_memory was
    # already deleted — the worst of both halves.
    try:
        await delete_thread_history(session_id=session_id)
    except Exception as e:  # noqa: BLE001 - best-effort like the other steps
        logger.warning(f"Failed to clear checkpoints for session_id={session_id}: {e}")

    # (1) Context engine mes_memory store — messages for this session. The bulk
    # DELETE is blocking SQLite, so it runs on a worker thread (audit-hygiene:
    # no store I/O on the event loop).
    from context_engine import delete_messages_by_session

    deleted = await asyncio.to_thread(delete_messages_by_session, session_id=session_id)
    logger.debug(f"Cleared {deleted} mes_memory message row(s) for session_id={session_id}")

    # (1.5) Queued user inputs — an ephemeral session's pending rows must not
    # outlive it (they are runtime state, not history).
    try:
        from server.service.stream.input_queue import get_default_queue

        removed_queued = await get_default_queue().delete_session(session_id)
        if removed_queued:
            logger.debug(
                f"Deleted {removed_queued} queued input row(s) for session_id={session_id}"
            )
    except Exception as e:  # noqa: BLE001 - a queue failure must not keep the session
        logger.warning(f"Failed to clear input queue for session_id={session_id}: {e}")

    # (2) Session-scoped planning stores — todos + task flows.
    try:
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store
        from agent.tools.todolist.registry import store_sqlite as todo_store

        cleared_todos = await todo_store.delete_todos_by_session(session_id)
        cleared_flows = await taskflow_store.delete_flows_by_session(session_id)
        logger.debug(
            f"Cleared {cleared_todos} todo row(s) and {cleared_flows} taskflow row(s) "
            f"for session_id={session_id}"
        )
    except Exception as e:
        logger.warning(f"Failed to clear planning stores for session_id={session_id}: {e}")

    # (2.5) High-risk guard — this session's keyword rows and executed-operation
    # ledger. Global keywords are deliberately kept (they are not session state).
    try:
        from agent.tools.pub_base.high_risk_guard_store import default_store as high_risk_store

        high_risk_store().purge_session(session_id)
    except Exception as e:  # noqa: BLE001 - a guard-store failure must not keep the session
        logger.warning(f"Failed to clear high-risk guard rows for session_id={session_id}: {e}")


async def _purge_session_runtime_resources(session_id: str) -> None:
    """Fail-open teardown of in-memory flags, background tasks, browser pages and module state."""
    # (3) In-memory HITL flag — a deleted session must not leave a pending flag
    # that keeps its (now nonexistent) thread "busy" for the drain loop.
    try:
        from server.service.stream.turn_runner import set_hitl_pending

        set_hitl_pending(session_id, False)
    except Exception as e:  # noqa: BLE001 - a flag reset must never block the purge
        logger.warning(f"Failed to clear the HITL flag for {session_id}: {e}")

    # (3.5) Background terminal tasks: the processes are children of THIS
    # process, so a deleted session's live commands must be terminated before
    # the output files go away with the folder (best-effort — a dead pid is the
    # common case, and the watcher already recorded that exit).
    try:
        from agent.tools.terminal.bg_registry import background_registry

        killed = background_registry.kill_session_tasks(session_id)
        if killed:
            logger.debug(f"Terminated {killed} background terminal task(s) for {session_id}")
    except Exception as e:
        logger.warning(f"Failed to terminate background terminal tasks for {session_id}: {e}")

    # (3.55) Browser pages owned by this session — the idle sweep (1800s)
    # would eventually close them, but a deleted session should release its
    # Chromium page immediately (each page is ~100-200 MB). Best-effort;
    # close_session is a no-op when the browser was never started for this
    # session, so calling it cannot spawn a browser.
    try:
        from server.service.browser_manager import get_browser_manager

        result = await get_browser_manager().close_session(session_id)
        if result.get("closed"):
            logger.debug(f"Closed {result['closed']} browser page(s) for {session_id}")
    except Exception as e:  # pragma: no cover - cleanup must never break the turn
        logger.warning(f"Failed to close browser pages for {session_id}: {e}")

    # (3.6) Module-level per-session dicts (audit M18): guardrail / interaction
    # locks and the shadow-git turn bookkeeping are keyed by session id and had
    # no other pruning path; a long-lived server would retain one entry per
    # session ever used. Fail-open per module.
    try:
        from agent.middlewares.thinking_control.core import (
            clear_session_state as clear_thinking_control_state,
        )
        from agent.middlewares.todo_continuation.core import (
            clear_session_state as clear_todo_continuation_state,
        )
        from agent.middlewares.tool_guardrails.core import (
            clear_session_state as clear_guardrail_locks,
        )
        from agent.middlewares.tool_resource_lock import clear_session_locks
        from agent.tools.pub_base.shadow_git import (
            clear_session_state as clear_shadow_git_state,
        )

        clear_guardrail_locks(session_id)
        clear_session_locks(session_id)
        clear_shadow_git_state(session_id)
        clear_thinking_control_state(session_id)
        clear_todo_continuation_state(session_id)
    except Exception as e:
        logger.warning(f"Failed to clear module-level session state for {session_id}: {e}")

    # (3.7) Read-before-write licenses: process-local entries for this session
    # must not outlive the session. The SQLite rows are purged in step (7.5).
    try:
        from agent.tools.pub_base.read_state import forget_session

        forget_session(session_id)
    except Exception as e:  # noqa: BLE001 - fail-open like every other step
        logger.warning(f"Failed to clear read licenses for session_id={session_id}: {e}")


async def _purge_session_disk_and_registers(session_id: str) -> None:
    """Remove the session folder, plan knowledge, register sessions and trajectory ledger."""
    # (4) Session folder under the sessions directory.
    path = Path(_session_folder(session_id))
    if path.exists() and path.is_dir():
        shutil.rmtree(path)

    # (5) Plan knowledge produced for this session's own plans (best-effort).
    try:
        from agent.tools.todolist.knowledge import clear_session_plan_knowledge

        purged = clear_session_plan_knowledge(session_id)
        logger.debug(f"Cleared {purged} plan-knowledge director(ies) for session_id={session_id}")
    except Exception as e:
        logger.warning(f"Failed to clear plan knowledge for session_id={session_id}: {e}")

    # (6) In-memory register sessions (e.g. StateRegisterMeM) and state_register_db — delete every keyed variable for this session.
    clear_all_register_sessions(session_id=session_id, clear_persistent_states=True)

    # (6.2) PathGuard's process-local denial tally — a deleted session must not
    # leave its counter behind (best-effort, like the other in-memory clears).
    try:
        from agent.middlewares.path_guard import clear_denials

        clear_denials(session_id)
    except Exception as e:  # pragma: no cover - cleanup must never break the turn
        logger.warning(f"Failed to clear PathGuard denials for {session_id}: {e}")

    # (6.3) Reminder catalogue throttle state — a module-level dict keyed by
    # session_id (turn counts + content hashes). clear_session drops the entry;
    # without it every deleted session leaves one dict behind (best-effort).
    try:
        from agent.middlewares.reminder_catalog.core import (
            clear_session as clear_reminder_throttle,
        )

        clear_reminder_throttle(session_id)
    except Exception as e:  # pragma: no cover - cleanup must never break the turn
        logger.warning(f"Failed to clear reminder catalogue throttle for {session_id}: {e}")

    # (6.5) Per-turn trajectory ledger — debug history for a session that no
    # longer exists must not survive it.
    try:
        from server.service.stream.trajectory import get_trajectory_store

        removed_trajectory = await get_trajectory_store().delete_session(session_id)
        if removed_trajectory:
            logger.debug(
                f"Deleted {removed_trajectory} trajectory event row(s) for session_id={session_id}"
            )
    except Exception as e:  # noqa: BLE001 - a metrics failure must not keep the session
        logger.warning(f"Failed to purge trajectory events for session_id={session_id}: {e}")


async def _purge_session_auxiliary_stores(session_id: str) -> None:
    """Fail-open deletes across evidence, read licenses, side-chat link, fork cache and notes."""
    # (7) Evidence ledger rows — one indexed DELETE per session (best-effort).
    try:
        from config.features import EVIDENCE_LEDGER

        if EVIDENCE_LEDGER["purge_on_session_delete"]:
            from agent.tools.pub_base.evidence_ledger import EvidenceLedger

            removed = await asyncio.to_thread(EvidenceLedger.purge_session, session_id)
            if removed:
                logger.debug(f"Deleted {removed} evidence row(s) for session_id={session_id}")
    except Exception as e:
        logger.warning(f"Failed to purge evidence for session_id={session_id}: {e}")

    # (7.5) Read licenses — persisted file-read state for this session.
    try:
        from agent.tools.pub_base.read_state import purge_read_licenses

        removed_licenses = await asyncio.to_thread(purge_read_licenses, session_id)
        if removed_licenses:
            logger.debug(f"Deleted {removed_licenses} read license(s) for session_id={session_id}")
    except Exception as e:  # noqa: BLE001 - fail-open like the other stores
        logger.warning(f"Failed to purge read licenses for session_id={session_id}: {e}")

    # (8) A side chat purged directly (not through its parent cascade) must not
    # leave a parent link pointing at a dead session.
    try:
        from server.DAO import side_chat_store

        side_chat_store.delete_side_chat(session_id)
    except Exception as e:  # noqa: BLE001 - fail-open: the data is already gone
        logger.warning(f"Failed to remove the side-chat link for {session_id}: {e}")

    # (8.5) Fork compression snapshot cache for this session.
    try:
        from agent.tools.taskflow.tools._fork_snapshot import clear_fork_snapshot

        if clear_fork_snapshot(session_id):
            logger.debug(f"Cleared fork snapshot cache for session_id={session_id}")
    except Exception as e:  # noqa: BLE001 - cache cleanup is best-effort
        logger.warning(f"Failed to clear fork snapshot cache for session_id={session_id}: {e}")

    # (9) Private plan notes produced by this session's subagents.
    try:
        from agent.tools.plan_notes.path import remove_plan_notes_dir

        if remove_plan_notes_dir(session_id):
            logger.debug(f"Deleted plan notes dir for session_id={session_id}")
    except Exception as e:  # noqa: BLE001 - cleanup must never break the purge
        logger.warning(f"Failed to delete plan notes for session_id={session_id}: {e}")


async def purge_session_data(session_id: str) -> None:
    """Purge one session's own stores (no descendant traversal).

    Shared by the main-session purge and by each child's cascade purge. The
    caller owns continuity saving and any sub-agent tree work.

    Deletes, in order:
      1. The session's rows from the context engine SQLite store
         (``mes_memory.db`` messages table).
      2. The session's todo rows (``todos.db``), task-flow rows
         (``taskflow_registry.db``) and their pending-injection records
         (``pending_injections``) — best-effort: an auxiliary-store failure
         is logged and never blocks the rest of the purge. Pre-isolation
         task-flow rows (``session_id = ''``) are never matched.
      3. The session's records from the sqlite checkpointer
         (``src/checkpoints/sqlite.db`` — checkpoints + writes).
      4. The session's folder under the ``sessions`` directory.
      5. The session's private plan-knowledge directories (session-scoped
         knowledge is keyed by plan identity, not by session; plans shared
         with another session through boulder ``session_ids`` are retained).
      6. The in-memory session state via ``clear_all_register_sessions``.
      7. The session's variables from the ``state_register_db`` SQLite store,
         then its read licenses (in-memory and the ``read_licenses`` rows in
         the shared registry DB).

    Raises:
        ValueError: If ``session_id`` is not a single safe path segment
            (the purge reaches ``shutil.rmtree``, so a traversal
            id must never get past this boundary).
    """
    if not is_safe_session_id(session_id):
        raise ValueError(f"invalid session_id: {session_id!r}")

    await _purge_session_db_stores(session_id)

    await _purge_session_runtime_resources(session_id)

    await _purge_session_disk_and_registers(session_id)

    await _purge_session_auxiliary_stores(session_id)


async def purge_subagent_subtree_for_session(
    main_session_id: str, *, reason: str = "session_purge"
) -> dict[str, int]:
    """Delete every descendant sub-agent run of one session, leaf stores included.

    Collects the whole requester tree BEFORE deleting registry rows (otherwise
    the BFS loses its edges), suppresses announce/delivery, kills live children,
    then purges each child's checkpoints, session folder, planning stores,
    state registers, attachments and registry row. Fail-open per child.
    """
    from agent.tools.subagent.control.kill import kill_subagent_run_admin
    from agent.tools.subagent.registry import (
        get_run,
        is_live_unended_run,
        list_descendant_runs,
        remove_run,
        update_run,
    )
    from agent.tools.subagent.registry.helpers import safe_remove_attachments_dir
    from agent.tools.subagent.registry.session_keys import denormalize_session_key

    root = denormalize_session_key(main_session_id)
    runs = list_descendant_runs(root)
    if not runs:
        return dict(descendants=0, checkpoints=0, registry_rows=0, attachments=0, errors=0)

    # Suppress delivery/announce before killing: a cancelled child must not
    # re-create a registry row or announce after this purge.
    for run in runs:
        try:
            update_run(
                run.run_id,
                suppress_announce_reason=reason,
                suppress_completion_delivery=True,
            )
        except Exception:
            logger.warning(
                "Failed to suppress subagent run {} during purge", run.run_id, exc_info=True
            )

    for run in runs:
        current = get_run(run.run_id) or run
        if is_live_unended_run(current):
            try:
                await kill_subagent_run_admin(current.run_id, reason=reason)
            except Exception:
                logger.warning(
                    "Failed to kill subagent run {} during purge", current.run_id, exc_info=True
                )

    deleted_checkpoints = 0
    deleted_rows = 0
    deleted_attachments = 0
    errors = 0
    for run in runs:
        try:
            await purge_session_data(run.child_session_key)
            await remove_run(run.run_id)
            deleted_rows += 1
            if run.attachments_dir:
                safe_remove_attachments_dir(run.attachments_dir, run.attachments_root_dir)
                deleted_attachments += 1
            # The checkpoint row count is not returned by delete_thread_history;
            # the call itself is the deletion. Count one logical thread per run.
            deleted_checkpoints += 1
        except Exception:
            errors += 1
            logger.warning("Failed to purge subagent run {}", run.run_id, exc_info=True)

    logger.info(
        "Purged subagent subtree of {}: descendants={}, registry_rows={}, "
        "checkpoint_threads={}, attachments={}, errors={}",
        main_session_id,
        len(runs),
        deleted_rows,
        deleted_checkpoints,
        deleted_attachments,
        errors,
    )
    return dict(
        descendants=len(runs),
        checkpoints=deleted_checkpoints,
        registry_rows=deleted_rows,
        attachments=deleted_attachments,
        errors=errors,
    )
