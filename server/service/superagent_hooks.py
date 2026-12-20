"""Production hook registration for the super-agent loopback seam.

The ``/internal/superagent/*`` routes in ``server.trigger.http.superagent``
dispatch to a hook registry.  Before this module is installed the registry is
empty and every call answers ``{"ok": true, "handled": false}`` — the side
process can probe the seam, but no work is actually done.  :func:`install`
wires the twelve handlers to the real Sherry backends at process start.

Design notes
------------
* Import-safe at module level: only stdlib + loguru are imported here.  Every
  agent/context_engine/runtime import is *lazy*, inside the handler, so tests
  and tooling can import this module without triggering the agent core's disk
  I/O or creating an import cycle.  The composition root (``server/__main__``)
  calls :func:`install` after ``init_agent_core()``.
* Idempotent: ``register_hook`` is last-writer-wins, so re-installing simply
  replaces the handlers with the same production callables.
* Fail-open: a hook must never turn a loopback call into a 500.  Each handler
  catches backend errors, logs them and returns an error payload so the side
  process can mark the effect failed instead of crashing the gateway.
* Direct direction only: Sherry -> super-agent event pushing stays opt-in and
  out of scope here; this module only implements super-agent -> Sherry hooks.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from loguru import logger

__all__ = ["HOOK_NAMES", "install"]

Hook = Callable[[dict[str, Any]], Any]

HOOK_NAMES: tuple[str, ...] = (
    "spawn",
    "cancel",
    "session.ensure",
    "session.exists",
    "session.inject",
    "session.heal",
    "session.add_messages",
    "session.truncate",
    "session.state",
    "session.jobs",
    "session.kill_job",
    "session.trajectory",
)

_DEFAULT_MAIN_SESSION = "superagent-main"
_TICKET_ENV_KEY = "DSH_SUPERAGENT_TICKET"


def _session_key(payload: dict[str, Any]) -> str:
    """Accept both the ``key`` (exists/state/jobs) and ``session_key`` shapes."""
    return str(
        payload.get("session_key")
        or payload.get("key")
        or payload.get("requester_session_key")
        or _DEFAULT_MAIN_SESSION
    )


def _error(name: str, exc: Exception, **extra: Any) -> dict[str, Any]:
    """Fail-open payload: report the exception class, keep internal detail in logs."""
    logger.warning("superagent hook {} failed: {}: {}", name, type(exc).__name__, exc)
    return {"ok": False, "error": type(exc).__name__, "hook": name, **extra}


# -- individual handlers ---------------------------------------------------


async def _spawn(payload: dict[str, Any]) -> dict[str, Any]:
    """Spawn a worker subagent of the persistent main session."""
    from agent.tools.subagent.spawn.core import spawn_subagent_direct
    from agent.tools.subagent.spawn.request import SpawnRequest
    from superagent.infra.environment import PREFIX

    env_raw = payload.get("env")
    env: dict[str, Any] = env_raw if isinstance(env_raw, dict) else {}
    ticket_id = str(payload.get("label") or env.get(_TICKET_ENV_KEY) or "")
    requester = str(payload.get("requester_session_key") or _DEFAULT_MAIN_SESSION)
    # The side process sends no free-form task: it carries the ticket id in
    # ``label`` and the rest of the work context in ``DSH_SUPERAGENT_*`` env.
    # Synthesise a concrete task so the child gets a real prompt, and forward
    # the same env so the worker can read its ticket/dir/name contract.
    dir_hint = str(env.get(f"{PREFIX}DIR", ""))
    name_hint = str(env.get(f"{PREFIX}NAME", ""))
    task = (
        f"Execute superagent ticket {ticket_id or '(unlabelled)'}. "
        f"Ticket id: {ticket_id}. Work name: {name_hint or 'n/a'}. "
        f"Working directory: {dir_hint or 'n/a'}. "
        "Use the ticket context injected in the task environment to determine the "
        "concrete change, then implement and verify it."
    )
    model = str(payload.get("step_model") or "") or None
    request = SpawnRequest(
        task=task,
        requester_session_key=requester,
        label=ticket_id or None,
        functional_role_hint=str(payload.get("functional_role") or "executor"),
        model=model,
        run_timeout_seconds=payload.get("run_timeout_seconds"),
        cwd=str(payload.get("cwd") or "") or None,
        expects_completion_message=bool(payload.get("expects_completion_message", True)),
        environment=env or None,
    )
    result = await spawn_subagent_direct(request)
    data = result.to_dict()
    if result.status != "accepted":
        logger.warning(
            "superagent spawn refused: status={} error={} label={}",
            result.status,
            result.error,
            ticket_id,
        )
    return {"run_id": result.run_id, "status": result.status, "spawn": data}


async def _cancel(payload: dict[str, Any]) -> dict[str, Any]:
    """Cancel a worker run and cascade to its descendants."""
    from agent.tools.subagent.control.kill import kill_subagent_run_with_cascade

    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return {"ok": False, "error": "missing run_id"}
    killed = await kill_subagent_run_with_cascade(run_id, reason="superagent_cancel")
    return {"killed": [record.run_id for record in killed], "run_id": run_id}


def _session_ensure(payload: dict[str, Any]) -> dict[str, Any]:
    """Sessions are derived from message rows: ensure is an idempotent no-op."""
    key = _session_key(payload)
    return {"ok": True, "key": key, "exists": _session_has_messages(key)}


def _session_has_messages(key: str) -> bool:
    from context_engine.store.core import session_has_messages

    return session_has_messages(key)


def _session_exists(payload: dict[str, Any]) -> dict[str, Any]:
    return {"exists": _session_has_messages(_session_key(payload))}


def _session_inject(payload: dict[str, Any]) -> dict[str, Any]:
    """Persist a candidate/notice into the main session's message store."""
    from context_engine.store.core import add_messages_sync
    from langchain_core.messages import HumanMessage

    key = _session_key(payload)
    text = str(payload.get("text") or "")
    channel = str(payload.get("channel") or "candidate")
    add_messages_sync(
        key,
        [HumanMessage(content=text, metadata={"origin": "superagent", "channel": channel})],
    )
    return {"ok": True, "key": key, "injected": True}


async def _session_truncate(payload: dict[str, Any]) -> dict[str, Any]:
    """Truncate checkpoint messages after a given turn (retry path)."""
    from agent.state_port import truncate_messages_after_turn

    key = _session_key(payload)
    after_turn = int(payload.get("after_turn") or 0)
    removed = await truncate_messages_after_turn(key, after_turn)
    return {"ok": True, "key": key, "removed": removed}


async def _session_heal(payload: dict[str, Any]) -> dict[str, Any]:
    """Heal an interrupted turn, or report nothing to heal."""
    from agent.state_port import heal_interrupted_turn, read_interrupt
    from pub.func import build_agent_config

    key = _session_key(payload)
    if await read_interrupt(key) is None:
        return {"ok": True, "key": key, "healed": False}
    reason = str(payload.get("reason") or "cancelled")
    if reason not in ("cancelled", "heartbeat_timeout"):
        reason = "cancelled"
    marker = await heal_interrupted_turn(
        key,
        build_agent_config(key),
        str(payload.get("partial_text") or ""),
        reason,  # type: ignore[arg-type]
    )
    return {"ok": True, "key": key, "healed": True, "marker_id": marker.marker_id}


def _session_add_messages(payload: dict[str, Any]) -> dict[str, Any]:
    """Deliver queued inputs into a worker session (by run_id or session_key)."""
    from agent.tools.subagent.registry import get_run
    from context_engine.store.core import add_messages_sync
    from langchain_core.messages import BaseMessage, HumanMessage

    key = _session_key(payload)
    run_id = str(payload.get("run_id") or "")
    if not payload.get("session_key") and run_id:
        run = get_run(run_id)
        if run is None:
            return {"ok": False, "error": "unknown run_id", "run_id": run_id}
        key = run.child_session_key
    raw = payload.get("messages") or []
    messages: list[BaseMessage] = [
        HumanMessage(content=str(item), metadata={"origin": "superagent", "via": "input"})
        for item in raw
        if isinstance(item, (str, int, float))
    ]
    if messages:
        add_messages_sync(key, messages)
    return {"ok": True, "key": key, "run_id": run_id or None, "added": len(messages)}


async def _session_state(payload: dict[str, Any]) -> dict[str, Any]:
    """Snapshot: whether the session has messages + live runtime state keys."""
    from runtime.session.state_register import state_register_mem

    key = _session_key(payload)
    return {
        "exists": _session_has_messages(key),
        "state": state_register_mem.get_all_states(key),
    }


def _session_jobs(payload: dict[str, Any]) -> dict[str, Any]:
    """List subagent runs requested by the session as background jobs."""
    from agent.tools.subagent.registry.queries import list_runs_for_requester

    key = _session_key(payload)
    runs = list_runs_for_requester(key)
    jobs = [
        {
            "id": run.run_id,
            "run_id": run.run_id,
            "child_session_key": run.child_session_key,
            "status": run.execution.status.value
            if hasattr(run.execution.status, "value")
            else str(run.execution.status),
            "label": run.label,
        }
        for run in runs
    ]
    return {"ok": True, "key": key, "jobs": jobs}


async def _session_kill_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Kill one background job — a subagent run first, then a terminal task."""
    from agent.tools.subagent.control.kill import kill_subagent_run_with_cascade
    from agent.tools.subagent.registry import get_run
    from agent.tools.terminal.bg_registry import background_registry

    key = _session_key(payload)
    job_id = str(payload.get("job_id") or "")
    if not job_id:
        return {"ok": False, "error": "missing job_id"}
    if get_run(job_id) is not None:
        killed = await kill_subagent_run_with_cascade(job_id, reason="superagent_kill_job")
        return {"ok": True, "job_id": job_id, "killed": [r.run_id for r in killed]}
    stopped = background_registry.kill_task(job_id, key)
    return {"ok": stopped, "job_id": job_id, "killed": [job_id] if stopped else []}


async def _session_trajectory(payload: dict[str, Any]) -> dict[str, Any]:
    """Read trajectory events for completion/relay handling."""
    from server.service.stream.trajectory import get_trajectory_store

    key = _session_key(payload)
    limit = int(payload.get("limit") or 1000)
    events = await get_trajectory_store().read(key, limit=limit)
    return {"ok": True, "key": key, "events": events}


_HANDLERS: dict[str, Hook] = {
    "spawn": _spawn,
    "cancel": _cancel,
    "session.ensure": _session_ensure,
    "session.exists": _session_exists,
    "session.inject": _session_inject,
    "session.heal": _session_heal,
    "session.add_messages": _session_add_messages,
    "session.truncate": _session_truncate,
    "session.state": _session_state,
    "session.jobs": _session_jobs,
    "session.kill_job": _session_kill_job,
    "session.trajectory": _session_trajectory,
}


def _guarded(name: str, handler: Hook) -> Hook:
    """Wrap a handler so a backend error never becomes a 500 on the loopback."""

    async def wrapped(payload: dict[str, Any]) -> Any:
        try:
            result = handler(payload)
            if hasattr(result, "__await__"):
                result = await result
            return result
        except Exception as exc:  # noqa: BLE001 — fail-open is the contract
            return _error(name, exc)

    return wrapped


def install(register_hook: Callable[[str, Hook | None], None]) -> None:
    """Register all twelve production hooks on the loopback seam (idempotent).

    ``register_hook`` is passed in by the composition root rather than imported
    here: ``server.service`` must not import ``server.trigger`` (import-linter
    layered dependency contract), and only the root sees both layers.
    """
    for name in HOOK_NAMES:
        register_hook(name, _guarded(name, _HANDLERS[name]))
    logger.info("superagent loopback: {} production hooks registered", len(HOOK_NAMES))
