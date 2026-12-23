"""Process-level registry for background terminal tasks.

``terminal(run_in_background=True)`` must return IMMEDIATELY while the child
keeps running, and the agent must be able to ask about it later in the session —
two facts this module owns:

* the task record (id, pid, command, output file, exit status), and
* a watcher that awaits the child's exit and then tells the world: a WS frame
  (``terminal_bg_exit``) for the UI and an auto-turn for the agent.

In-memory and process-level on purpose: the tasks are CHILDREN of this process,
so a server restart leaves nothing worth persisting — process shutdown tree-kills
the live ones via :meth:`kill_all` rather than leaving them orphaned; state is
scoped per session and capped by ``TERMINAL_BG``. Every notification step is
fail-open — losing a notice must never lose the task.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from loguru import logger

from runtime.session.turn_scope import clear_stale_turn

from config.features import TERMINAL_BG
from pub.func.message.eviction import get_eviction_dir

__all__ = ["BackgroundTask", "BackgroundTaskRegistry", "background_registry"]


@dataclass
class BackgroundTask:
    """One backgrounded terminal command."""

    task_id: str
    session_id: str
    pid: int | None
    command: str
    output_path: Path | None
    started_at: float  # time.monotonic()
    pgid: int | None = None  # process-group id recorded at spawn (tree cleanup)
    status: str = "running"  # running | completed | failed | killed
    exit_code: int | None = None
    live: bool = False  # whether a watcher still holds the process handle
    #: Set for an ADOPTED task (timeout → background): the task's output lives
    #: in a ``.sherry-tmp-stdout-*`` file the adopted child still holds an fd to,
    #: and this is the retained ``evicted/`` path the file is moved to once the
    #: child exits (a rename mid-run would fail on Windows and diverge on POSIX).
    retained_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        """The JSON shape the query tools and the WS frame share."""
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "pid": self.pid,
            "command": self.command,
            "output_path": str(self.output_path) if self.output_path else None,
            "status": self.status,
            "exit_code": self.exit_code,
        }


def _normalize_status(status: str) -> str:
    """ZCode's ``QTr``: every stop-shaped state reports ``killed``."""
    if status in ("killed", "cancelled", "timed_out", "stopped"):
        return "killed"
    if status == "completed":
        return "completed"
    return "failed"


def _build_task_notification(task: BackgroundTask) -> str:
    """The ``<task-notification>`` XML injected as the background-task auto-turn.

    Mirrors ZCode's format: the status is normalized, the summary names the
    command and (for a normal exit) the exit code, and no instruction or
    restart prompt is added — whether the agent asks to restart is emergent
    model behaviour.
    """
    status = _normalize_status(task.status)
    command = task.command or "Bash background command"
    if status == "killed":
        summary = f'Background command "{command}" was stopped'
    elif status == "completed":
        code = f" (exit code {task.exit_code})" if task.exit_code is not None else ""
        summary = f'Background command "{command}" completed{code}'
    else:
        code = f" with exit code {task.exit_code}" if task.exit_code is not None else ""
        summary = f'Background command "{command}" failed{code}'
    lines = [
        "<task-notification>",
        f"<task-id>{task.task_id}</task-id>",
    ]
    if task.output_path:
        lines.append(f"<output-file>{task.output_path}</output-file>")
    lines.append(f"<status>{status}</status>")
    lines.append(f"<summary>{summary}</summary>")
    lines.append("</task-notification>")
    return "\n".join(lines)


class _SyncPopenWait:
    """Adapter exposing ``async wait()`` over a sync ``subprocess.Popen``.

    ``bg_registry._watch`` only calls ``await proc.wait()``, so this tiny
    adapter lets a ``python_repl`` Popen child share the terminal watcher's
    full exit sequence via ``asyncio.to_thread``.
    """

    def __init__(self, proc: Any) -> None:
        self._proc = proc

    async def wait(self) -> int:
        return int(await asyncio.to_thread(self._proc.wait))


class BackgroundTaskRegistry:
    """The registry + the watcher ledger (one instance, ``background_registry``)."""

    def __init__(self) -> None:
        self._tasks: dict[str, BackgroundTask] = {}
        # Strong references: an asyncio.Task is garbage-collected the moment
        # nothing holds it, and a collected watcher would silently stop watching
        # (the same pattern subagent/announce/core.py uses).
        self._watchers: set[asyncio.Task[None]] = set()

    # ── queries ──────────────────────────────────────────────────────────────

    def get(self, task_id: str) -> BackgroundTask | None:
        return self._tasks.get(task_id)

    def list_session(self, session_id: str) -> list[BackgroundTask]:
        """This session's tasks, newest first."""
        return sorted(
            (task for task in self._tasks.values() if task.session_id == session_id),
            key=lambda task: task.started_at,
            reverse=True,
        )

    def running_count(self, session_id: str) -> int:
        return sum(
            1
            for task in self._tasks.values()
            if task.session_id == session_id and task.status == "running"
        )

    # ── registration ─────────────────────────────────────────────────────────

    def register(self, task: BackgroundTask) -> None:
        self._tasks[task.task_id] = task

    def update(self, task_id: str, *, status: str, exit_code: int | None = None) -> None:
        task = self._tasks.get(task_id)
        if task is None:
            return
        task.status = status
        task.exit_code = exit_code
        task.live = False

    def kill_session_tasks(self, session_id: str) -> int:
        """Kill the process TREE of every still-running task of one session.

        Session deletion is the one place a background task is not preserved.
        The group recorded at spawn is killed (SIGTERM → bounded SIGKILL), so a
        background shell's children do not survive the cleanup. Best-effort by
        design; the session directory is removed right after by the caller.
        """
        from types import SimpleNamespace

        from agent.tools.pub_base.process_reap import _SyncProcess, kill_process_tree

        killed = 0
        for task in self.list_session(session_id):
            if task.status != "running" or task.pid is None:
                continue
            try:
                kill_process_tree(
                    # pid-only stand-in: the group path reads ``pid`` and the
                    # direct-reap step is getattr-guarded (see process_reap)
                    cast("_SyncProcess", SimpleNamespace(pid=task.pid)),
                    pgid=task.pgid or task.pid,
                    grace=1.0,
                )
                killed += 1
            except (OSError, ProcessLookupError):
                pass  # already dead: the watcher already recorded that
            self.update(task.task_id, status="killed")
        return killed

    def kill_task(self, task_id: str, session_id: str | None = None) -> bool:
        """Kill ONE background task's process tree (command-level cancel).

        ``kill_session_tasks``' tree-kill, scoped to a single id: the same
        SIGTERM→bounded-SIGKILL on the process group recorded at spawn, so a
        shell's children die with it. The watcher still owns the EXIT side — it
        observes the death and pushes the notification — which is why the status
        is set here first: the UI shows "killed" the moment the signal lands,
        and ``_watch`` must not overwrite it (see there).

        Refused (``False``, nothing signalled) when the id is unknown, belongs to
        another session, or its process already exited — the caller reports that
        as a normal failure, never as an exception (F5/F6).
        """
        from types import SimpleNamespace

        from agent.tools.pub_base.process_reap import _SyncProcess, kill_process_tree

        task = self._tasks.get(str(task_id or "").strip())
        if task is None:
            return False
        if session_id is not None and task.session_id != str(session_id or ""):
            return False
        if task.status != "running" or task.pid is None:
            return False
        try:
            kill_process_tree(
                # pid-only stand-in: see kill_session_tasks
                cast("_SyncProcess", SimpleNamespace(pid=task.pid)),
                pgid=task.pgid or task.pid,
                grace=1.0,
            )
        except (OSError, ProcessLookupError):
            pass  # already dead: the watcher records that
        self.update(task.task_id, status="killed")
        logger.info("background task {} ({}) killed on request", task.task_id, task.command[:80])
        return True

    def kill_all(self, *, budget: float = 0.5) -> int:
        """Tree-kill every still-running task in every session (OS-exit path).

        The signal handler's daemon thread calls this immediately before
        ``os._exit``. Unlike :meth:`kill_session_tasks` it spans ALL sessions,
        and it must stay synchronous and bounded: one wedged child must never
        hold the process open past its shutdown window.

        ``kill_process_tree`` normally gets a generous ``grace``/``kill_grace``
        pair, but doing 1s+5s serially per task would blow that window. The
        caller's total ``budget`` is instead split across the live targets
        (floored at 10ms each) and BOTH phases get the same slice: SIGTERM →
        bounded wait → SIGKILL → bounded wait. Every group is signalled; a slow
        one is force-killed within its slice. Returns the number of tasks whose
        status was settled to ``killed``.
        """
        from types import SimpleNamespace

        from agent.tools.pub_base.process_reap import _SyncProcess, kill_process_tree

        targets = [
            task
            for task in self._tasks.values()
            if task.status == "running" and task.pid is not None
        ]
        if not targets:
            return 0

        slice_seconds = max(0.01, max(0.0, budget) / len(targets))
        settled = 0
        for task in targets:
            try:
                kill_process_tree(
                    # pid-only stand-in: see kill_session_tasks
                    cast("_SyncProcess", SimpleNamespace(pid=task.pid)),
                    pgid=task.pgid or task.pid,
                    grace=slice_seconds,
                    kill_grace=slice_seconds,
                )
            except Exception:  # noqa: BLE001 - one bad handle must not block exit
                logger.debug("shutdown: tree kill failed for task {}", task.task_id, exc_info=True)
            self.update(task.task_id, status="killed")
            settled += 1
        logger.info("shutdown: settled {} background task tree(s)", settled)
        return settled

    # ── the watcher ──────────────────────────────────────────────────────────

    def start_watcher(
        self, task_id: str, proc: asyncio.subprocess.Process, session_id: str
    ) -> None:
        """Watch ``proc`` to its exit, then notify (never blocks the caller)."""
        task = asyncio.create_task(self._watch(task_id, proc, session_id))
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    def start_popen_watcher(
        self,
        task_id: str,
        proc: Any,
        session_id: str,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        """Watch a sync ``subprocess.Popen`` via the SAME ``_watch`` path.

        ``python_repl`` adopts timed-out scripts into this registry too, but it
        spawns with ``subprocess.Popen`` (sync ``wait()``) while terminal uses
        ``asyncio.subprocess.Process``. ``to_thread(proc.wait)`` bridges the
        blocking wait off the event loop, and the adapter lets ``_watch`` run
        its full exit sequence unchanged: retain adopted output, settle status,
        push the WS frame and trigger the auto-turn.

        Safe to call from a worker thread (``asyncio.to_thread`` in
        ``python_repl._arun``): when ``loop`` is given, the watcher task is
        scheduled on that owning loop via ``call_soon_threadsafe``. With no
        running loop at all (sync caller), a daemon thread runs ``_watch`` on
        its own loop so the task still settles and notifies.
        """
        watcher = _SyncPopenWait(proc)
        target_loop = loop
        if target_loop is None:
            try:
                target_loop = asyncio.get_running_loop()
            except RuntimeError:
                target_loop = None
        if target_loop is not None and not target_loop.is_closed():
            target_loop.call_soon_threadsafe(self._schedule_watcher, task_id, watcher, session_id)
            return
        import threading

        def _watch_in_thread() -> None:
            asyncio.run(self._watch(task_id, watcher, session_id))

        threading.Thread(target=_watch_in_thread, daemon=True).start()

    def _schedule_watcher(
        self, task_id: str, proc: asyncio.subprocess.Process | _SyncPopenWait, session_id: str
    ) -> None:
        """Create and retain a watcher task on the owning event loop."""
        task = asyncio.create_task(self._watch(task_id, proc, session_id))
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    async def _watch(
        self, task_id: str, proc: asyncio.subprocess.Process | _SyncPopenWait, session_id: str
    ) -> None:
        """Await the child's exit and announce it. Fail-open at every step."""
        try:
            exit_code = await proc.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a broken handle is still an exit
            logger.warning("background task {}: wait failed: {}", task_id, exc)
            exit_code = -1
        task = self._tasks.get(task_id)
        if task is None:
            return
        self._retain_adopted_output(task)
        if task.status == "killed":
            # A killed process exits non-zero, but "failed" is the wrong story:
            # the user/agent stopped it. Keep the status, record only the code.
            task.exit_code = exit_code
            task.live = False
        else:
            self.update(
                task_id,
                status="completed" if exit_code == 0 else "failed",
                exit_code=exit_code,
            )
        # The watcher inherited the registering turn's context at
        # ``create_task`` time; by exit that turn is long finished. Clear the
        # stale turn_id (keeping the session) so the exit event is not
        # misattributed to a turn that ended hours ago.
        with clear_stale_turn():
            logger.info(
                "background task {} (session {}) exited with code {} (status {})",
                task_id,
                session_id,
                exit_code,
                task.status,
            )
            if not TERMINAL_BG["notify_on_exit"]:
                return
            await self._push_exit_notification(task)
            await self._trigger_auto_turn(task)

    def _retain_adopted_output(self, task: BackgroundTask) -> None:
        """Move an adopted task's temp output into its retained evicted/ path.

        The child is dead by now, so the rename that was impossible mid-run
        (Windows locks a file with an open child handle) succeeds. Fail-open:
        a failed move leaves the task pointing at the temp file, which the next
        write into that session directory sweeps anyway.
        """
        source, dest = task.output_path, task.retained_path
        if source is None or dest is None or not source.exists():
            return
        try:
            import shutil

            shutil.move(str(source), str(dest))
            task.output_path = dest
        except OSError:
            logger.debug("background task {}: adopted output retention move failed", task.task_id)

    async def push_started(self, task: BackgroundTask) -> None:
        """Best-effort ``terminal_bg_started`` frame (the UI's "a task exists" edge).

        Pushed after registration so a panel that is already open adds the row
        without polling; a failure only logs (a socket problem must never cost a
        spawn).
        """
        try:
            from runtime.session.ws_push import broadcast_to_session

            await broadcast_to_session(
                task.session_id,
                {
                    "event": "terminal_bg_started",
                    "session_id": task.session_id,
                    "content": task.to_dict(),
                },
                ensure_ascii=False,
            )
        except Exception as exc:  # noqa: BLE001 - a dead socket must not matter
            logger.debug("background task {}: started push failed: {}", task.task_id, exc)

    async def _push_exit_notification(self, task: BackgroundTask) -> None:
        """Best-effort WS frame (same shape/pattern as the TaskFlow progress push)."""
        try:
            from runtime.session.ws_push import broadcast_to_session

            payload = {
                "event": "terminal_bg_exit",
                "session_id": task.session_id,
                "content": {
                    "task_id": task.task_id,
                    "exit_code": task.exit_code,
                    "command": task.command,
                    # The panel's terminal state: running → one of these. `reason`
                    # separates "stopped by a person" from "the command failed".
                    "status": task.status,
                    "reason": "killed" if task.status == "killed" else "exited",
                },
            }
            await broadcast_to_session(task.session_id, payload, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001 - a dead socket must not matter
            logger.debug("background task {}: WS push failed: {}", task.task_id, exc)

        # The panel badge + notification center carry the structured row; the
        # in-chat system.notice is what makes the completion visible in the
        # CONVERSATION (between turns, where the user is actually looking)
        # without persisting anything. First consumer of the protocol (plan
        # §1.3 internal-push path).
        try:
            from runtime.session.system_notice import push_system_notice

            exit_code = task.exit_code
            failed = task.status == "killed" or (exit_code is not None and exit_code != 0)
            command = (task.command or "").split()[0] if task.command else "command"
            await push_system_notice(
                task.session_id,
                title=f"Background {command} "
                + ("was stopped" if task.status == "killed" else f"exited (code {exit_code})"),
                content=f"$ {task.command}",
                level="warning" if failed else "success",
                source="tool:terminal",
            )
        except Exception as exc:  # noqa: BLE001 - a notice must never matter
            logger.debug("background task {}: notice push failed: {}", task.task_id, exc)

    async def _trigger_auto_turn(self, task: BackgroundTask) -> None:
        """Wake the agent with the exit report (same path the enforcer uses)."""
        try:
            from langchain_core.messages import HumanMessage

            from runtime import hooks

            trigger = hooks.resolve(hooks.MAYBE_TRIGGER_AUTO_TURN)
            if trigger is None:
                return  # evals / tests: no server owns the trigger
            session_key = f"agent:main:session:{task.session_id}"
            await trigger(
                session_key,
                HumanMessage(
                    content=_build_task_notification(task),
                    metadata={"origin": "background_task", "internal": True},
                ),
            )
        except Exception as exc:  # noqa: BLE001 - the notice is best-effort
            logger.debug("background task {}: auto-turn trigger failed: {}", task.task_id, exc)


#: The process-level singleton (tasks are children of THIS process).
background_registry = BackgroundTaskRegistry()


def read_output_tail(path: Path, max_bytes: int | None = None) -> str:
    """The LAST ``max_bytes`` of a background task's output file.

    A bounded tail read: ``stat`` the size, seek to ``size - limit`` and read —
    a multi-GB log costs the same as a small one. The label names the total so
    the model knows the head was skipped.
    """
    limit = int(max_bytes if max_bytes is not None else TERMINAL_BG["output_max_read_bytes"])
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    if size == 0:
        return ""
    offset = max(0, size - limit)
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    if offset > 0:
        return f"...[showing the last {len(data)} of {size} bytes]\n{text}"
    return text


def open_background_output(session_id: str, task_id: str) -> Path | None:
    """Create (and return) the retained output file for one background task.

    Retained means RETAINED: the file lives under the session's ``evicted/``
    directory — the same place every other oversized payload is kept, so session
    deletion removes it and nothing sweeps it while the task is alive. ``None``
    for an unsafe session id (nothing is written outside ``SESSIONS_DIR``).
    """
    directory = get_eviction_dir(session_id)
    if directory is None:
        return None
    path = directory / f"terminal-bg-{task_id}.log"
    path.touch()
    return path


def discard_background_output(task: BackgroundTask) -> None:
    """Remove a task's output file (refused spawn, session teardown)."""
    if task.output_path is None:
        return
    try:
        task.output_path.unlink(missing_ok=True)
    except OSError:
        logger.debug("background task {}: output file removal failed", task.task_id)
