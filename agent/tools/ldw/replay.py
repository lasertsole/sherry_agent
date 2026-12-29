"""LDW replay entry: lazy compile, cross-process journal, and degradation result."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from config.features import LDW
from config.path import PLAN_KNOWLEDGE_DIR, SRC_DIR
from agent.tools.subagent.ldw_shim import InMemoryJournalStore, SqliteWorkflowStore, run_workflow
from agent.tools.subagent.registry.session_keys import normalize_session_key
from agent.tools.todolist.knowledge.identity import (
    replay_plan_key,
    resolve_session_plan_identity,
)

from .compiler import build_orchestrate, compile_plan_to_workflow, render_step_result
from .leaf import register_roster
from .scripts import load_ldw_script, write_ldw_script

_REPLAY_LOCKS: dict[str, asyncio.Lock] = {}


def resolve_journal_path(configured: str) -> Path:
    """Resolve the LDW journal against SRC_DIR (APP_HOME/src), never ROOT_DIR.

    A relative journal path is runtime DATA: in a packaged or multi-tenant
    deployment ``APP_HOME != ROOT_DIR``, so anchoring it at the code directory
    either loses the journal on container rebuild or lets tenants share one
    file. Absolute paths stay untouched.
    """
    path = Path(configured)
    return path if path.is_absolute() else Path(SRC_DIR) / path


def _lock(plan_key: str) -> asyncio.Lock:
    lock = _REPLAY_LOCKS.get(plan_key)
    if lock is None:
        lock = asyncio.Lock()
        _REPLAY_LOCKS[plan_key] = lock
    return lock


def _count_path(plan_key: str) -> Path | None:
    if not plan_key or any(
        ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
        for ch in plan_key
    ):
        return None
    return PLAN_KNOWLEDGE_DIR / plan_key / "ldw-replay.json"


def replay_count(plan_key: str) -> int:
    path = _count_path(plan_key)
    if path is None or not path.is_file():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return max(0, int(payload.get("count") or 0))
    except (OSError, ValueError, TypeError):
        return 0


def _increment_replay_count(plan_key: str) -> int:
    path = _count_path(plan_key)
    if path is None:
        return 0
    count = replay_count(plan_key) + 1
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"count": count}), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        logger.exception("LDW replay: failed to persist replay count for {}", plan_key)
    return count


def _find_flow_id(session_id: str) -> str:
    try:
        from agent.tools.todolist.registry.store_sqlite import get_todos_sync

        for todo in get_todos_sync(session_id) or []:
            flow_id = str(todo.get("flow_id") or "").strip()
            if flow_id:
                return flow_id
    except Exception:
        logger.debug("LDW replay: no flow id from todos for {}", session_id, exc_info=True)
    try:
        # No todo row can exist for standalone/legacy/test flows; fall back to
        # the session's newest non-superseded TaskFlow so workflow_replay does
        # not answer "no plan identity" when a flow clearly exists.
        from agent.tools.taskflow.registry.store_sqlite import get_all_flows_sync

        for flow in get_all_flows_sync(session_id, "all"):
            if flow.get("superseded_by"):
                continue
            flow_id = str(flow.get("flow_id") or "").strip()
            if flow_id:
                return flow_id
    except Exception:
        logger.debug("LDW replay: flow fallback lookup failed for {}", session_id, exc_info=True)
    return ""


def plan_knowledge_from_flow(session_id: str, *, flow_id: str = "") -> dict[str, Any] | None:
    """Read the TaskFlow DAG and turn it into compile input."""
    flow_id = flow_id or _find_flow_id(session_id)
    if not flow_id:
        return None
    try:
        from agent.tools.taskflow.registry.store_sqlite import get_flow_sync

        flow = get_flow_sync(flow_id, session_id)
    except Exception:
        logger.exception("LDW replay: cannot read flow {}", flow_id)
        return None
    if not flow:
        return None
    state = flow.get("state") or {}
    raw_steps = state.get("steps") or []
    if not isinstance(raw_steps, list) or not raw_steps:
        return None
    goal_text = str(state.get("description") or "").strip() or None
    identity = resolve_session_plan_identity(session_id)
    contract_keys = (
        "extra_tools",
        "response_schema",
        "step_model",
        "judge_criteria",
        "validation_criteria",
        "step_timeout_seconds",
        "retry_policy",
        "skills",
        "expected_params",
        "input_bindings",
        "priority",
        "file_deps",
        "aggregate_deps",
    )
    steps: list[dict[str, Any]] = []
    for step in raw_steps:
        if not isinstance(step, dict):
            continue
        item: dict[str, Any] = {
            "step_id": str(step.get("step_id") or ""),
            "task": str(step.get("task") or ""),
            "functional_role": str(step.get("functional_role") or "executor"),
            "depends_on": [str(dep) for dep in (step.get("depends_on") or [])],
        }
        for key in contract_keys:
            if step.get(key) is not None:
                item[key] = step[key]
        steps.append(item)
    return {
        # Goal-aware: two tasks sharing one plan file get separate replay
        # counters, journals and compiled scripts. Knowledge storage keeps the
        # plain identity.key (see identity.replay_plan_key).
        "plan_key": replay_plan_key(identity, session_id, goal_text),
        "plan_name": identity.plan_name if identity else "",
        "flow_id": flow_id,
        "steps": steps,
    }


def plan_knowledge_from_todolist(session_id: str) -> dict[str, Any] | None:
    """Read standalone todos (no flow_id) as an independently replayable plan.

    A standalone todolist is a linear TaskFlow: each work item becomes one
    executor step. The goal-aware plan key comes from the todo contents, so
    different todolists compile to different LDW scripts with separate
    journals and replay counters. TaskFlow-linked todos are skipped — they are
    already represented by the flow knowledge.
    """
    try:
        from agent.tools.todolist.registry.store_sqlite import get_todos_sync

        todos = get_todos_sync(session_id) or []
    except Exception:
        logger.exception("LDW replay: cannot read todos for {}", session_id)
        return None

    work: list[dict[str, Any]] = []
    for todo in todos:
        if not isinstance(todo, dict):
            continue
        if str(todo.get("flow_id") or "").strip():
            continue
        if str(todo.get("status") or "").strip().lower() == "cancelled":
            continue
        work.append(todo)
    if not work:
        return None

    identity = resolve_session_plan_identity(session_id)
    goal_text = (
        " ".join(str(todo.get("content") or "").strip() for todo in work[:3])[:200].strip() or None
    )
    steps: list[dict[str, Any]] = []
    for index, todo in enumerate(work, start=1):
        todo_id = str(todo.get("todo_id") or index)
        steps.append(
            {
                "step_id": f"todo-{todo_id}",
                "task": str(todo.get("content") or ""),
                "functional_role": "executor",
                "depends_on": [],
            }
        )
    return {
        "plan_key": replay_plan_key(identity, session_id, goal_text),
        "plan_name": identity.plan_name if identity else "",
        "flow_id": "",
        "steps": steps,
    }


def resolve_plan_knowledge(session_id: str, *, flow_id: str = "") -> list[dict[str, Any]]:
    """Resolve independent plan-knowledge building blocks for ``session_id``.

    Returns zero to two items. A TaskFlow DAG and a standalone todolist are
    never merged: each has its own goal-aware plan key, LDW script, journal and
    replay count. Replay matches each block independently and concatenates only
    at replay time, so a reusable flow is not polluted by one-off debug todos.
    """
    items: list[dict[str, Any]] = []
    flow_knowledge = plan_knowledge_from_flow(session_id, flow_id=flow_id)
    if flow_knowledge is not None:
        items.append(flow_knowledge)
    todo_knowledge = plan_knowledge_from_todolist(session_id)
    if todo_knowledge is not None:
        items.append(todo_knowledge)
    return items


async def _run_ldw(
    plan_key: str,
    meta: dict[str, Any],
    session_id: str,
    variant_input: str,
) -> dict[str, Any]:
    orchestrate = build_orchestrate(meta, variant_input)
    leaf_calls: list[str] = []
    roster = register_roster(meta, session_id, on_leaf_call=leaf_calls.append)
    step_ids = [str(step.get("step_id")) for step in (meta.get("steps") or [])]
    structured_ids = {
        str(step.get("step_id"))
        for step in (meta.get("steps") or [])
        if isinstance(step.get("response_schema"), dict)
    }
    store = None
    try:
        if LDW["journal_path"] and SqliteWorkflowStore is not None:
            path = resolve_journal_path(str(LDW["journal_path"]))
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                store = await SqliteWorkflowStore.open(path)
                journal = store.journal_for(plan_key)
            except Exception:
                logger.exception("LDW replay: sqlite journal unavailable; using memory")
                store = None
                journal = InMemoryJournalStore()
        else:
            journal = InMemoryJournalStore()

        run_error = ""
        try:
            raw_results = await asyncio.wait_for(
                run_workflow(orchestrate, roster=roster, journal=journal),
                timeout=float(LDW["real_replay_timeout_s"]),
            )
        except TimeoutError:
            raw_results = {}
            run_error = f"LDW replay timed out after {LDW['real_replay_timeout_s']}s"
            logger.warning("LDW replay: {} ({})", run_error, plan_key)
        except Exception as exc:  # noqa: BLE001 - a failed workflow degrades, it does not abort
            raw_results = {}
            run_error = f"{type(exc).__name__}: {exc}"
            logger.exception("LDW replay: workflow failed for {}", plan_key)

        results = {
            step_id: (
                None
                if value is None
                else render_step_result(value, structured=step_id in structured_ids)
            )
            for step_id, value in (raw_results or {}).items()
        }
        # A failed/timed-out workflow may return no entries at all: every step
        # that produced no result is a failure candidate for the fallback.
        failed = [step_id for step_id in step_ids if results.get(step_id) is None]
        outcome: dict[str, Any] = {
            "plan_key": plan_key,
            "status": "partial" if failed else "ok",
            "results": results,
            "failed_steps": failed,
            "journal_hits": max(0, len(step_ids) - len(leaf_calls)),
            "leaf_calls": len(leaf_calls),
        }
        if run_error:
            outcome["error"] = run_error
        if failed and LDW["auto_degrade_enabled"]:
            if len(failed) > int(LDW["max_failed_steps"]):
                outcome["degrade_skipped"] = (
                    f"{len(failed)} failed steps exceeds max_failed_steps={LDW['max_failed_steps']}"
                )
            else:
                from .taskflow_adapter import run_taskflow_fallback

                succeeded = {
                    str(step_id): result
                    for step_id, result in results.items()
                    if result is not None
                }
                try:
                    degraded = await run_taskflow_fallback(
                        session_id,
                        plan_key,
                        meta,
                        succeeded,
                        variant_input,
                        journal=journal,
                        repair=bool(LDW["repair_enabled"]),
                    )
                    outcome["degraded"] = degraded
                    if degraded.get("status") == "ok":
                        outcome["status"] = "degraded"
                    else:
                        outcome["status"] = "partial"
                        if degraded.get("error"):
                            outcome["degrade_error"] = str(degraded["error"])
                except Exception as exc:  # noqa: BLE001 - degrade is fail-open
                    logger.exception("LDW replay: TaskFlow degradation failed for {}", plan_key)
                    outcome["degrade_error"] = str(exc)
        return outcome
    finally:
        if store is not None:
            try:
                await store.aclose()
            except Exception:
                logger.debug("LDW replay: sqlite store close failed", exc_info=True)


async def replay_plan(
    session_id: str,
    *,
    plan_key: str = "",
    variant_input: str = "",
    flow_id: str = "",
    force: bool = False,
    degrade: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Replay one plan through LDW after the replay-count threshold.

    Below the threshold this returns ``status="taskflow"``; the caller should run
    the normal TaskFlow path. A missing script is compiled from the current
    TaskFlow DAG when possible, then retried once.
    """

    def _event(action: str, ok: bool, reason: str, **detail: Any) -> None:
        try:
            from agent.trajectory_events import record_experience_event

            record_experience_event(session_id, "ldw", action, ok, reason, **detail)
        except Exception:  # noqa: BLE001 - telemetry only
            logger.debug("LDW replay: event failed", exc_info=True)

    if not LDW["enabled"]:
        _event("replay", False, "disabled")
        return {"status": "disabled", "plan_key": plan_key}
    sid = normalize_session_key(session_id)
    identity = resolve_session_plan_identity(sid)
    if not plan_key:
        items = resolve_plan_knowledge(sid, flow_id=flow_id)
        plan_key = str((items[0] if items else {}).get("plan_key") or "")
    if not plan_key:
        plan_key = identity.key if identity else ""
    if not plan_key:
        _event("replay", False, "no_plan")
        return {"status": "no_plan", "plan_key": ""}

    async with _lock(plan_key):
        count = _increment_replay_count(plan_key)
        if not force and count < int(LDW["min_replays"]):
            _event(
                "replay",
                False,
                "below_min_replays",
                plan_key=plan_key,
                replay_count=count,
                min_replays=int(LDW["min_replays"]),
            )
            return {
                "status": "taskflow",
                "plan_key": plan_key,
                "replay_count": count,
                "min_replays": int(LDW["min_replays"]),
            }

        meta = load_ldw_script(plan_key)
        if meta is None:
            # Preset Roles → Advanced: flow replay compilation is global-only. An
            # EXISTING script still replays (the switch governs compilation,
            # not playback); a missing one is not compiled while it is off.
            from runtime.session.extraction import flow_extraction_enabled

            if not flow_extraction_enabled(sid):
                _event(
                    "replay",
                    False,
                    "flow_extraction_disabled",
                    plan_key=plan_key,
                    replay_count=count,
                )
                return {
                    "status": "flow_extraction_disabled",
                    "plan_key": plan_key,
                    "replay_count": count,
                }
            items = resolve_plan_knowledge(sid, flow_id=flow_id)
            knowledge = next((item for item in items if item.get("plan_key") == plan_key), None)
            if knowledge is None:
                _event("replay", False, "no_workflow", plan_key=plan_key, replay_count=count)
                return {"status": "no_workflow", "plan_key": plan_key, "replay_count": count}
            try:
                meta = compile_plan_to_workflow(knowledge)
            except ValueError as exc:
                _event("compile", False, str(exc), plan_key=plan_key)
                return {"status": "no_workflow", "plan_key": plan_key, "error": str(exc)}
            write_ldw_script(plan_key, meta)
            _event("compile", True, "compiled_on_miss", plan_key=plan_key)
            meta = load_ldw_script(plan_key) or meta
        try:
            outcome = await _run_ldw(plan_key, meta, sid, variant_input)
        except Exception as exc:  # noqa: BLE001 - replay is fail-open
            logger.exception("LDW replay failed for {}", plan_key)
            _event("replay", False, f"error: {exc}", plan_key=plan_key, replay_count=count)
            return {"status": "error", "plan_key": plan_key, "error": str(exc)}
        outcome["replay_count"] = count
        if outcome.get("status") == "partial" and "degraded" not in outcome and degrade is not None:
            try:
                outcome["degraded"] = await degrade(plan_key, outcome)
            except Exception as exc:  # noqa: BLE001
                logger.exception("LDW degradation failed for {}", plan_key)
                outcome["degrade_error"] = str(exc)
        degraded = outcome.get("degraded") or {}
        _event(
            "replay",
            outcome.get("status") in {"ok", "degraded"},
            str(outcome.get("status") or ""),
            plan_key=plan_key,
            replay_count=count,
            failed_steps=len(outcome.get("failed_steps") or []),
            degraded=bool(degraded),
            repaired=bool(degraded.get("repaired")),
            degrade_error=str(outcome.get("degrade_error") or ""),
        )
        return outcome
