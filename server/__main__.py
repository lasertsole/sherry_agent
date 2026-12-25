import asyncio
import os
import shutil
import signal
import sys
import threading
import time

import nest_asyncio
from logs import init_logger
from loguru import logger
from config import STATIC_DIR, SRC_DIR
from server.service.startup import StartupError, assert_port_available
from config import API_HOST, API_PORT
from config.network_settings import get_network_setting
from config.path import load_env

# Fix UnicodeEncodeError for emoji in Windows GBK terminal
for _stream in (sys.stdout, sys.stderr):
    _encoding = str(getattr(_stream, "encoding", "") or "").lower()
    if _encoding in ("gbk", "gb2312", "gb18030"):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if callable(_reconfigure):
            _reconfigure(encoding="utf-8", errors="replace")

# Fix nested event loop conflicts
nest_asyncio.apply()

init_logger()

# Load .env and init LangSmith (must be before any LangChain imports).
# LangSmith settings live in .network (see config/network_settings.py).
load_env()
if bool(get_network_setting("LANGSMITH_TRACING_V2")) and str(
    get_network_setting("LANGSMITH_API_KEY")
):
    os.environ["LANGCHAIN_TRACING_V2"] = "true"
    os.environ["LANGSMITH_API_KEY"] = str(get_network_setting("LANGSMITH_API_KEY"))
    os.environ["LANGSMITH_PROJECT"] = str(get_network_setting("LANGSMITH_PROJECT"))
    logger.info("LangSmith tracing enabled -> project: {}", os.environ["LANGSMITH_PROJECT"])
else:
    logger.debug(
        "LangSmith not configured (set LANGSMITH_TRACING_V2=true and LANGSMITH_API_KEY "
        "in .network to enable)"
    )


#: Seconds the signal handler gives the Rust listener to drain in-flight
#: requests before the process exits. Overridable for slow shutdown targets.
_SHUTDOWN_GRACE_SECONDS = float(os.getenv("SHERRY_SHUTDOWN_GRACE_SECONDS", "3"))

#: Extra time (after the request-drain grace window) allowed for the one real
#: orphan source: terminal background children. Deliberately small — the process
#: hard-exits immediately afterwards, so cleanup never waits on a slow child.
_SHUTDOWN_CLEANUP_BUDGET_SECONDS = 0.5

#: Bounded window for the main loop to process the in-flight task cancellations
#: requested by :func:`_cancel_inflight_turns` before the hard exit.
_SHUTDOWN_CANCEL_SETTLE_SECONDS = 0.05

_shutdown_started = False


def _cancel_inflight_turns() -> int:
    """Ask live turn / subagent tasks to cancel before ``os._exit``.

    The hard exit kills every coroutine anyway, but an explicit cancellation
    gives their ``finally`` / ``CancelledError`` handlers a brief, bounded
    window to flush checkpoints, release state and mark runs interrupted.
    Runs on the signal daemon thread while Robyn owns the main loop, so every
    cancel is dispatched via ``call_soon_threadsafe`` on the task's own loop —
    never ``task.cancel()`` directly across threads. Fail-open: a closed loop
    or an unreadable registry must never block the exit.
    """
    tasks: list[asyncio.Task] = []
    try:
        from server.trigger.ws.messages import _active_tasks

        tasks.extend(task for task in list(_active_tasks.values()) if not task.done())
    except Exception:  # noqa: BLE001 - a lookup failure must not block exit
        logger.debug("shutdown: active-turn lookup failed", exc_info=True)
    try:
        from agent.tools.subagent.registry.task_refs import _task_refs

        tasks.extend(task for task in list(_task_refs.values()) if not task.done())
    except Exception:  # noqa: BLE001 - a lookup failure must not block exit
        logger.debug("shutdown: subagent task lookup failed", exc_info=True)

    cancelled = 0
    seen: set[int] = set()
    for task in tasks:
        if id(task) in seen:
            continue
        seen.add(id(task))
        try:
            task.get_loop().call_soon_threadsafe(task.cancel)
            cancelled += 1
        except Exception:  # noqa: BLE001 - loop may already be closed
            logger.debug("shutdown: task cancellation skipped", exc_info=True)
    if cancelled:
        logger.info("shutdown: requested cancellation of {} in-flight task(s)", cancelled)
        time.sleep(min(_SHUTDOWN_CANCEL_SETTLE_SECONDS, _SHUTDOWN_CLEANUP_BUDGET_SECONDS))
    return cancelled


def _do_graceful_cleanup() -> None:
    """Synchronously settle shutdown-owned subsystems before ``os._exit``.

    In-process turns and subagent tasks are asked to cancel via
    :func:`_cancel_inflight_turns` (thread-safe, bounded settle window — not
    awaited to completion), and the model daemons are detached children with
    their own idle watchdog. The remaining shutdown-owned subsystems are
    settled within a bounded budget:

    * terminal background commands (the one child that would survive the hard
      exit) via the bounded ``background_registry.kill_all`` sweep;
    * the subagent EventBusBridge consume loop via ``stop_bridge`` (thread-safe
      cancel scheduled onto its owning loop);
    * the subagent registry sweeper and its deferred-cleanup timers via the
      bounded sync ``shutdown_sweeper_blocking`` seam.

    Runs on the signal daemon thread while Robyn owns the main loop, so this
    MUST stay synchronous and bounded (no ``await``, no unbounded drain). Every
    step is fail-open: a teardown error must never block the exit.
    """
    _cancel_inflight_turns()

    kill_on_exit = True
    try:
        from config.features import TERMINAL_BG

        kill_on_exit = bool(TERMINAL_BG["kill_on_shutdown"])
    except Exception:  # noqa: BLE001 - an unreadable config must not block exit
        logger.debug("shutdown: kill_on_shutdown lookup failed", exc_info=True)

    if kill_on_exit:
        try:
            from agent.tools.terminal.bg_registry import background_registry

            killed = background_registry.kill_all(budget=_SHUTDOWN_CLEANUP_BUDGET_SECONDS)
            if killed:
                logger.info("shutdown: settled {} live background task(s)", killed)
        except Exception:  # noqa: BLE001 - teardown must never block the exit
            logger.debug("shutdown: background cleanup skipped", exc_info=True)

    try:
        from agent.tools.subagent.events import stop_bridge

        stop_bridge()
    except Exception:  # noqa: BLE001 - teardown must never block the exit
        logger.debug("shutdown: EventBusBridge stop skipped", exc_info=True)

    try:
        from agent.tools.subagent.registry import shutdown_sweeper_blocking

        if shutdown_sweeper_blocking(timeout=_SHUTDOWN_CLEANUP_BUDGET_SECONDS / 2):
            logger.info("shutdown: subagent sweeper settled")
    except Exception:  # noqa: BLE001 - teardown must never block the exit
        logger.debug("shutdown: subagent sweeper stop skipped", exc_info=True)


def _graceful_exit_after_signal(signum: int, _frame: object) -> None:
    """Let the listener drain, then exit the process.

    Robyn 0.84 with ``processes=1`` runs the server IN this process: its Python
    signal handlers are registered only after the blocking ``server.start()``
    call, so they never install, and the Rust core merely stops accepting --
    ``server.start()`` never returns and the process needs SIGKILL. The handler
    must therefore be installed BEFORE ``app.start`` (see
    :func:`_install_shutdown_handlers`). It cannot unwind the Rust call, so it
    schedules a bounded exit on a daemon thread: the Rust listener stops on the
    signal, in-flight requests get the grace window, then the browser child is
    torn down, the exit is marked clean, and the process hard-exits.
    """
    global _shutdown_started
    if _shutdown_started:
        return
    _shutdown_started = True
    logger.info("Shutdown signal {} received; exiting in {}s", signum, _SHUTDOWN_GRACE_SECONDS)

    def _finish() -> None:
        time.sleep(max(0.0, _SHUTDOWN_GRACE_SECONDS))
        _do_graceful_cleanup()
        try:
            from server.service.browser_manager import shutdown_browser_blocking

            shutdown_browser_blocking()
        except Exception:  # noqa: BLE001 - teardown must never block the exit
            logger.debug("shutdown: browser teardown skipped", exc_info=True)
        try:
            from runtime.process.crash_loop_breaker import mark_clean_exit

            mark_clean_exit()
        except Exception:  # noqa: BLE001 - teardown must never block the exit
            logger.warning(
                "shutdown: could not write clean-exit marker (next boot may be treated as crash)",
                exc_info=True,
            )
        try:
            logger.complete()
        except Exception:  # noqa: BLE001 - logging is advisory at exit
            logger.debug("shutdown: log flush skipped", exc_info=True)
        os._exit(0)

    threading.Thread(target=_finish, name="shutdown-exit", daemon=True).start()


def _install_shutdown_handlers() -> None:
    """Install SIGTERM/SIGINT handlers before Robyn enters its blocking call."""
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _graceful_exit_after_signal)
        except (OSError, ValueError):  # platform may lack the signal
            logger.debug("shutdown: could not install handler for {}", sig)


def _warn_on_low_iteration_budgets() -> None:
    """Surface a below-default iteration ceiling at boot (fail-open).

    Every reader clamps to the field's default-based floor; this check only
    makes a hand-edited ``sherry.jsonc`` visible in the log instead of letting
    the clamp look like a silent settings change.
    """
    try:
        from config.sherry_settings import load_sherry_settings
        from runtime.session.extraction import min_iterations_for

        settings = load_sherry_settings()
    except Exception:  # noqa: BLE001 - a boot warning must never block startup
        logger.debug("iteration budget startup check skipped", exc_info=True)
        return
    for field in ("iteration_budget_main", "iteration_budget_sub"):
        raw = settings.get(f"extraction.{field}")
        if raw is None:
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        floor = min_iterations_for(field)
        if value < floor:
            logger.warning(
                "extraction.{} is below its default {}; reads clamp to the default",
                field,
                floor,
            )


async def _start_loop_watchdog() -> None:
    """Start the loop-liveness watchdog on Robyn's event loop."""
    from agent.middlewares.heartbeat_staleness.loop_watchdog import start_loop_liveness_watchdog

    try:
        start_loop_liveness_watchdog(asyncio.get_running_loop())
    except Exception:
        logger.exception("loop-liveness watchdog failed to start; continuing without it")


def _record_boot_and_gate() -> bool:
    """Provider registry, crash-loop gate, MAX_TOKEN gate, budget warn.

    Returns ``True`` when the crash-loop breaker tripped (HTTP-only mode).
    """
    # Provider registry injection: config.schema must not import models, so the
    # registry (self-registering on import) is pulled in explicitly here as a
    # boot guarantee. Idempotent — import of models.providers already registers.
    from models.providers.registry import register_provider_registry

    register_provider_registry()

    # Crash-loop gate (runtime.process.crash_loop_breaker): record this boot before
    # any background service is allowed to start. The clean-exit marker is
    # ONE-SHOT, so it must be read BEFORE record_boot consumes it.
    import atexit

    from loguru import logger

    import runtime.process.crash_loop_breaker as breaker
    from runtime.process.crash_loop_breaker import mark_clean_exit, was_last_exit_clean

    _prev_exit_clean = was_last_exit_clean()
    tripped = breaker.record_boot(clean=_prev_exit_clean, reason="startup")
    # Clean-exit self-heal: a graceful shutdown marks the next boot clean, so
    # normal restarts never accumulate unclean boots. No auto-reset otherwise.
    atexit.register(mark_clean_exit)

    if tripped:
        # Crash loop (3+ unclean boots in 5 min): enter HTTP-only mode.
        # The curator and cron imports below are skipped entirely (their
        # background threads are the crash loop's fuel); the trigger import
        # is kept so HTTP/WS routes stay available for inspection and
        # manual intervention.
        os.environ["SHERRY_HTTP_ONLY"] = "1"
        logger.critical(
            "CrashLoopBreaker TRIPPED (3+ unclean boots within 5 min): entering "
            "HTTP-only mode -- curator and cron background services are DISABLED, "
            "HTTP/WS still served. Self-heal: exit cleanly once (atexit marker "
            "clears the trip on next boot). Manual reset: delete {}",
            SRC_DIR / "data" / "boot_lifecycle.json",
        )

    # MAX_TOKEN gate (config.features.token_guard): both agents must run on a
    # >= 200K context window. Fail fast BEFORE any agent-core work, so a
    # misconfigured .env can never serve a crippled agent.
    from config.features import (
        LLM_CLIENT_DEFAULTS,
        assert_agent_windows_valid,
    )

    _main_raw = os.getenv("MAIN_LLM_MAX_TOKEN", "").strip()
    _aux_raw = os.getenv("AUXILIARY_LLM_MAX_TOKEN", "").strip()

    # Resolve effective values (mirrors main_llm.py / auxiliary_llm/core.py logic):
    # an unset AUXILIARY_LLM_MAX_TOKEN falls back to
    # LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"] = 121072 (< 200K), so leaving
    # it unset blocks startup too. Local mode (AUXILIARY_LLM_MODEL_LOCAL=true)
    # is NOT exempt.
    _main_val = int(_main_raw) if _main_raw else None
    _aux_val = int(_aux_raw) if _aux_raw else LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"]

    # The DESKTOP app (the Tauri shell passes the bare --sherry-desktop flag;
    # SHERRY_DESKTOP=1 is the transitional env fallback) ships with an
    # empty configuration on purpose: the user's first run has no API keys yet,
    # so refusing to serve would leave a window that can never be configured.
    # An UNCONFIGURED model serves + warns (the Model Config panel writes the .env,
    # and the next launch picks it up); a CONFIGURED-but-invalid one still
    # aborts, exactly like a server.
    _unconfigured = _main_val is None and not _aux_raw
    from config.path import SHERRY_DESKTOP

    _desktop = SHERRY_DESKTOP
    # The helper validates EVERY role family (200K context floor, 8K output
    # floor) and requires the main agent's windows to be the largest; it
    # reproduces the unset-auxiliary fallback the comment above describes.
    try:
        assert_agent_windows_valid()
    except Exception as e:
        if _desktop and _unconfigured:
            logger.warning(
                "Desktop first run: no model configured yet — serving so the UI can "
                "open 模型配置. Chat turns fail with a configuration error until an "
                "LLM is set up, and the backend must be restarted afterwards. ({})",
                e,
            )
        else:
            logger.critical("STARTUP ABORTED: {}", e)
            raise SystemExit(1) from e

    _warn_on_low_iteration_budgets()
    return tripped


def _init_agent_core_and_hooks() -> None:
    """Wire skills hooks, run legacy DB migration, init agent core."""
    # Explicit agent-core initialization: skills snapshot + memory store +
    # main tools. Moved out of agent.core import time so tests/tooling can
    # import agent.core without disk I/O. Must run
    # before serving requests and before any lazy agent.core consumer.
    # Runs unconditionally (also in HTTP-only mode): HTTP requests still
    # need the agent core.
    from agent.core import init as init_agent_core

    # Skills decoupling hook wiring (runtime/hooks.py): the skills package
    # resolves the server-owned SkillSpector scanner and the agent-owned
    # background tool builders through the process registry instead of
    # importing server/agent directly. Registered BEFORE init_agent_core()
    # because the boot snapshot (build_skills_snapshot) runs the built-in
    # security scan, and before init_cron() because cron jobs build their
    # agent from the tool-builder hook. Idempotent: registration is
    # last-writer-wins.
    from agent.tools import (
        build_python_repl_tool,
        build_read_file_tool,
        build_write_file_tool,
    )
    from runtime import hooks
    from server.service.skills.scanner import build_reject_message, scan_skill

    hooks.register(hooks.SCAN_SKILL, scan_skill)
    hooks.register(hooks.BUILD_REJECT_MESSAGE, build_reject_message)
    hooks.register(
        hooks.BUILD_BACKGROUND_AGENT_TOOLS,
        lambda: [build_python_repl_tool(), build_read_file_tool(), build_write_file_tool()],
    )

    # One-time legacy -> shared-registry DB migration. Must run before any
    # store opens its database; the function is idempotent, backs up each
    # legacy file, and treats a failure as non-fatal.
    from server.service.session.registry_migration import migrate_legacy_registry_dbs

    migrate_legacy_registry_dbs()

    init_agent_core()


def _init_background_services(tripped: bool) -> None:
    """Start curator/cron background threads unless crash-loop tripped."""
    if not tripped:
        # run curator to maintain auto-skills — starts the curator background
        # thread (moved out of context_engine.curator import time)
        from context_engine.curator import init as init_curator

        init_curator()

        # run core service thread — starts the cron-service background thread
        # (moved out of cron.scripts.base import time)
        from skills.builtin.core.cron.scripts import init as init_cron

        init_cron()


def _init_trigger_and_runtime_hooks():
    """Register routes and wire runtime hooks; return the Robyn ``app``."""
    import atexit

    from runtime import hooks

    # Register all HTTP/WS/channel/subagent routes and handlers explicitly
    # (moved out of server.trigger import time)
    from .trigger import app, init as init_trigger

    init_trigger()

    # Super-agent loopback hooks (server/service/superagent_hooks.py): the
    # /internal/superagent/* routes dispatch through a hook registry that is
    # empty until installed.  Wire the twelve production handlers here, after
    # init_trigger() (routes registered) and init_agent_core() (backends ready).
    # Idempotent and fail-open: every handler catches its own backend errors so
    # a loopback call never 500s the gateway.  HTTP-only crash-loop mode still
    # installs, matching the unconditional route registration above.
    from server.service.superagent_hooks import install as install_superagent_hooks
    from server.trigger.http.superagent import register_hook as register_superagent_hook

    install_superagent_hooks(register_superagent_hook)

    # Runtime hook wiring (runtime/hooks.py): the agent layer resolves
    # server-owned callbacks through the process registry instead of reaching
    # up into server — this is what breaks the agent <-> server import cycle.
    # The composition root is the only place that may see both layers; run
    # AFTER init_trigger() so the trigger modules finished importing (the WS
    # task table exists and turn_runner's own provider push already ran).
    # Idempotent: registration is last-writer-wins.
    from server.service.lifecycle import auto_turn as auto_turn_service
    from server.trigger.ws import messages as ws_messages

    hooks.register(hooks.MAYBE_TRIGGER_AUTO_TURN, auto_turn_service.maybe_trigger_auto_turn)
    hooks.register(hooks.AUTO_TURN_MODULE, lambda: auto_turn_service)
    hooks.register(hooks.WS_ACTIVE_TASKS, lambda: ws_messages._active_tasks)

    # Fan-out for agent-side producers (the subagent load gate): they resolve
    # this instead of importing the concrete runtime module (audit L8).
    from runtime.session.ws_push import broadcast_to_session

    hooks.register(hooks.WS_PUSH, broadcast_to_session)

    # Agent-controllable browser (opt-in): the browser_* tools resolve the
    # process-wide manager through this hook (agent/** cannot import server/**).
    # Registration is unconditional — the manager itself still answers nothing
    # while BROWSER_AGENT["enabled"] is 0 (no launch, routes 404). The exit
    # handler signals the Chromium child by its exact PID (see the helper).
    from server.service.browser_manager import get_browser_manager, shutdown_browser_blocking

    hooks.register(hooks.BROWSER_MANAGER, get_browser_manager)
    atexit.register(shutdown_browser_blocking)
    return app


def _run_boot_recovery_sweeps() -> None:
    """Run fail-open boot housekeeping, recovery and lane lifecycle gate."""
    # Checkpoint housekeeping: the ONE global keep-latest prune runs here, at
    # boot — it used to run inside built_agent(), i.e. every turn, which made
    # the shared checkpoint DB take a competing writer per turn (SQLITE_BUSY
    # turn failures) and let a concurrent commit land between the prune's
    # SELECT and DELETE. Fail-open: a locked DB never blocks startup.
    from server.service.session.checkpoint import clean_checkpoints_at_boot

    asyncio.run(clean_checkpoints_at_boot())

    # Fork worktree recovery: prune stale registrations and remove orphan
    # sherry-fork-* dirs left by a fork that died before its finally block.
    # Fail-open like the other boot sweeps: a broken git never blocks startup.
    from agent.tools.pub_base.worktree import worktree_orphan_dirs, worktree_prune

    try:
        worktree_prune()
        for _orphan in worktree_orphan_dirs():
            shutil.rmtree(_orphan, ignore_errors=True)
    except Exception:
        logger.exception("fork worktree recovery failed; starting anyway")

    # Boot reconciliation: HITL-pending flags, dangling tool calls and CLAIMED
    # queue rows all live in memory (or in a turn that died), so a restart
    # silently forgets them. Every step is fail-open and the scan is capped —
    # a broken session costs its own probe, never startup.
    from server.service.interrupt.boot_recovery import reconcile_at_boot

    try:
        asyncio.run(reconcile_at_boot())
    except Exception:
        logger.exception("boot recovery failed; starting anyway")

    # Meeting auto-adjourn: a live meeting's loop lives in the old process, so
    # after a restart its in_progress/waiting_user rows are cancelled with the
    # process_restart reason. Fail-open like the other boot sweeps.
    from agent.meeting.startup import auto_adjourn_at_boot

    try:
        asyncio.run(auto_adjourn_at_boot())
    except Exception:
        logger.exception("meeting boot recovery failed; starting anyway")

    # Read-license orphan sweep: delete persisted read licenses not touched in
    # 30 days. A stale license's mtime:size token is expired anyway, so the
    # rows serve no CAS purpose. Fail-open like the other boot sweeps.
    from agent.tools.pub_base.read_state import purge_stale_read_licenses

    try:
        removed = purge_stale_read_licenses()
        if removed:
            logger.info("purged {} stale read license(s) at boot", removed)
    except Exception:
        logger.exception("read-license orphan sweep failed; starting anyway")

    # Restart-recovery effects: opt-in (effects.enabled + effects.restart_replay).
    # The terminal declarations and intent replay are async, so they use the
    # same one-shot loop style as boot recovery.
    from server.service.effects.boot import run_restart_recovery

    try:
        asyncio.run(run_restart_recovery())
    except Exception:
        logger.exception("effects restart recovery failed; starting anyway")

    # Lane lifecycle: fail-fast config validation + drain gate, before app.start().
    from server.service.lane_lifecycle import install_lane_lifecycle

    install_lane_lifecycle()


def _prime_auth_and_session_state() -> None:
    """Seed auth storage / janitor and prime in-memory session caches."""
    # Login protection: create/seed its storage before serving, then start the
    # janitor that prunes expired token revocations. `SHERRY_AUTH_ENABLED` only
    # seeds a FRESH row — the runtime switch belongs to the account menu.
    from config.features import AUTH
    from server.DAO import auth_store
    from server.service import auth_service

    try:
        seeded = asyncio.run(auth_store.seed_auth_enabled_once(AUTH["enabled"]))
        settings = asyncio.run(auth_store.get_auth_settings())
        logger.info(
            "auth: login protection {} (seeded={}, {} user account(s))",
            "ENABLED" if settings["enabled"] else "disabled",
            seeded,
            asyncio.run(auth_store.account_exists()),
        )
    except Exception:
        logger.exception("auth: storage initialization failed; login protection unavailable")
    auth_service.start_blacklist_cleanup()

    # Warm the session project-directory cache: the agent-side readers are
    # mem-only, so an unprimed tier after a restart silently serves the process
    # default (see runtime/session/project_dir.py::prime_mem_from_store). The
    # shadow-checkpoint notice baseline rides the same pass: a lost token would silently
    # re-baseline and swallow a checkpoint change the agent still needs to hear about.
    from runtime.session.git_head import prime_git_head_from_store
    from runtime.session.project_dir import prime_mem_from_store
    from runtime.session.team_scope import prime_team_ids_into_mem
    from runtime.session.tenant import prime_tenant_ids_into_mem

    prime_mem_from_store()
    prime_git_head_from_store()
    prime_team_ids_into_mem()
    prime_tenant_ids_into_mem()


def _configure_static_and_start(app) -> None:
    """Pin single worker, mount static dirs, register startup/shutdown, serve."""
    # Pin robyn to a single worker process. `--fast` sets processes=(cpu*2)+1,
    # spawning a process pool; every in-memory registry (relation_register,
    # state registers, input queues, subagent registry) lives per-process, so
    # a WS connection registered in one worker is invisible to a turn running
    # in another — chunk/done frames get silently dropped (websocket=None).
    app.config.processes = 1
    app.config.workers = 1

    # Configuring Static File Directory Hosting
    # `static/` is a build artifact and absent in a fresh checkout, where Robyn
    # logs `[ERROR] Specified path is not a directory` and skips the mount —
    # create it first, like the /images directory below.
    static_dir = STATIC_DIR.absolute()
    static_dir.mkdir(parents=True, exist_ok=True)
    app.serve_directory(
        route="/static",  # URL prefix accessed by the client.
        directory_path=static_dir.as_posix(),
    )

    # Ensure the /images upload directory exists before serving it statically.
    images_dir = SRC_DIR / "images"
    images_dir.mkdir(parents=True, exist_ok=True)

    app.serve_directory(route="/images", directory_path=os.path.join(os.getcwd(), str(images_dir)))

    # Ensure the /audio and /video upload directories exist before serving them statically.
    audio_dir = SRC_DIR / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    app.serve_directory(route="/audio", directory_path=os.path.join(os.getcwd(), str(audio_dir)))

    video_dir = SRC_DIR / "video"
    video_dir.mkdir(parents=True, exist_ok=True)

    app.serve_directory(route="/video", directory_path=os.path.join(os.getcwd(), str(video_dir)))

    # The effect worker needs the server's long-lived loop, so it starts from
    # the Robyn startup event instead of a one-shot asyncio.run. The function
    # is a no-op unless effects.enabled + effects.worker_enabled are on.
    async def _start_effects_worker() -> None:
        from server.service.effects.boot import start_worker

        try:
            await start_worker()
        except Exception:
            logger.exception("effects worker failed to start; continuing without it")

    app.startup_handler(_start_effects_worker)
    app.startup_handler(_start_loop_watchdog)

    # BEFORE app.start: Robyn's own handlers are registered after a blocking
    # in-process server call, so with processes=1 they never run (see the
    # helper). Installing here keeps SIGTERM/SIGINT able to stop the process.
    _install_shutdown_handlers()

    assert_port_available(API_HOST, API_PORT)
    app.start(host=API_HOST, port=API_PORT, _check_port=False)


def _boot_and_serve() -> None:
    tripped = _record_boot_and_gate()
    _init_agent_core_and_hooks()
    _init_background_services(tripped)
    app = _init_trigger_and_runtime_hooks()
    _run_boot_recovery_sweeps()
    _prime_auth_and_session_state()
    _configure_static_and_start(app)


def main() -> None:
    """Boot and serve (the packaged desktop entry calls this too).

    Pre-flight checks in library modules raise typed ``StartupError``; only
    this entrypoint turns a failed check into a process exit code.
    """
    try:
        _boot_and_serve()
    except StartupError as exc:
        logger.critical("STARTUP ABORTED: {}", exc)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
