"""— before_model middleware: drain subagent-completion steering injections.

The announce pipeline queues busy-session completion messages
into the per-session ``SteeringQueue`` (memory + SQLite). This middleware is the
parent-turn ingestion point: at ``before_model`` it rehydrates + drains the
session's queue and returns ``{"messages": [carrier, ...]}`` so the
``add_messages`` reducer injects the rebuilt ``HumanMessage`` carriers right
before the next model call (same graph, same checkpoint persistence).

Design guarantees:

- blank/missing ``session_id`` → no-op (never break the turn);
- empty queue → no-op;
- ``drain`` marks SQLite rows CONSUMED → re-injection impossible; consumed
  tombstones are pruned once over the cap (oldest first), PENDING rows stay;
- completion coalescing routes an intermediate same-flow completion here
  instead of EventBus/auto-turn; the last completion wakes the parent, and this
  drain injects every queued carrier in one model call;
- drained completions whose TaskFlow now has READY ``auto: false`` checkpoint
  steps append a manual-dispatch hint, so the parent knows to review upstream
  results and dispatch explicitly (fail-open; advisory only);
- checkpoint persistence makes HITL-resume replays safe (queued items are
  drained exactly once, before the resumed turn's model call);
- every failure is swallowed (log + return None) — the drain must never
  break the parent turn.

Memory backflow: a non-empty drain also reconciles the shared
``MEMORY.md``/``USER.md`` files with the process-wide ``MemoryStore`` (reload
from disk, then persist) so anything a child session wrote is visible to the
parent turn. Like the drain itself, the reconcile is fail-open.

The sync ``before_model`` is best-effort: production turns are async-only
(``astream``/``ainvoke``). Inside a running event loop it is a debug-logged
no-op; otherwise it runs the async impl via the shared ``pub.func.run_async``
bridge (persistent loop, no per-call loop churn).
"""

from __future__ import annotations

import asyncio
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage
from loguru import logger
from pub.func.run_async import run_async

__all__ = ["SubagentCompletionDrainMiddleware", "is_internal_completion"]

# Always-on programmatic gate: appended to the drained batch when the session has
# no passing verification evidence, so the parent must verify before completing.
_VERIFICATION_GATE_MESSAGE = (
    "[GATE] Completion blocked: verification evidence missing or failing. "
    "Run verification commands (test/lint/build) before completing."
)

# Injector provenance, persisted as the human row's ``origin``: the chat renders
# a non-user origin as a neutral system card instead of a bubble the user "wrote"
# (see context_engine/store/core.py for the origin contract).
_GATE_ORIGIN = "quality_gate"
_GATE_METADATA = {"origin": _GATE_ORIGIN, "internal": True}


def _completion_gate_violated(session_key: str) -> bool:
    """True when the session lacks passing verification evidence.

    Fail-open: an unavailable collector or any lookup error is treated as
    "not violated" so the drain never becomes a hard block.
    """
    try:
        from agent.tools.taskflow.evidence_collector import collect_evidence_state

        state = collect_evidence_state(session_key=session_key)
    except Exception:  # noqa: BLE001 - optional probe; never block the turn
        logger.exception("completion drain: evidence lookup failed; skipping gate")
        return False
    if state is None:
        return True
    # A stale or re-verified-broken row is not a pass: the gate must read the
    # same signals the finish gates do, or a child whose work was invalidated by
    # a later write would drain without the parent ever being told.
    return state.is_blocking()


def is_internal_completion(msg: Any) -> bool:
    """True when ``msg`` carries the frozen task-4 completion metadata contract.

    Contract (completion_message.py): messages carry
    ``metadata = {"internal": True, "provenance": "subagent_completion",
    "run_id": ..., "status": ...}`` on ``BaseMessage.metadata`` (NOT
    additional_kwargs). Only ``internal`` + ``provenance`` are load-bearing
    here: rehydrated carriers cannot restore ``status`` (``PendingInjection`` API gap).
    """
    meta = getattr(msg, "metadata", None) or {}
    return bool(meta.get("internal")) and meta.get("provenance") == "subagent_completion"


#: Backward-compatible private alias (D19 step 1): ``iteration_budget`` used to
#: import the private name across middleware boundaries. New consumers import
#: :func:`is_internal_completion`; this alias keeps any existing private-name
#: references and monkeypatches working unchanged.
_is_internal_completion = is_internal_completion


def _drained_flow_ids(items: list[Any]) -> list[str]:
    """Distinct TaskFlow ids carried by drained completion records (best-effort)."""
    flow_ids: list[str] = []
    for item in items:
        flow_id = _item_flow_id(item)
        if flow_id and flow_id not in flow_ids:
            flow_ids.append(flow_id)
    return flow_ids


def _item_flow_id(item: Any) -> str:
    record = getattr(item, "record", None)
    flow_id = ""
    if isinstance(record, dict):
        flow_id = str(record.get("flow_id") or "").strip()
    else:
        flow_id = str(getattr(record, "flow_id", "") or "").strip()
    if not flow_id:
        message = getattr(item, "message", None)
        metadata = getattr(message, "metadata", None) or {}
        if isinstance(metadata, dict):
            flow_id = str(metadata.get("flow_id") or "").strip()
    return flow_id


async def _drained_flows_have_passing_evidence(session_id: str, items: list[Any]) -> bool:
    """True when every drained completion belongs to a fully-done TaskFlow with passing evidence.

    A TaskFlow child's verification rows are recorded under the child session
    with ``flow_id`` in the shared ledger. The parent session itself may have
    no verification row, so the main-session-only gate would otherwise force a
    redundant parent verification pass after every completed flow. Fail-open:
    any missing/partial/failing/stale flow evidence keeps the existing gate.
    """
    if not items:
        return False
    flow_ids: list[str] = []
    for item in items:
        flow_id = _item_flow_id(item)
        if not flow_id:
            return False  # non-TaskFlow completion keeps the main-session gate
        if flow_id not in flow_ids:
            flow_ids.append(flow_id)
    if not flow_ids:
        return False
    try:
        from agent.tools.taskflow.evidence_collector import collect_evidence_state
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    except Exception:
        logger.exception("completion drain: flow evidence imports failed; keeping gate")
        return False
    for flow_id in flow_ids:
        try:
            flow = await taskflow_store.get_flow(flow_id, session_id)
        except Exception:
            logger.exception("completion drain: flow lookup failed for {}", flow_id)
            return False
        if not flow:
            return False
        status = str(flow.get("status") or "").strip()
        if status in ("failed", "cancelled"):
            return False
        steps = list((flow.get("state") or {}).get("steps") or [])
        if not steps:
            return False
        if any(
            not isinstance(step, dict) or str(step.get("status") or "") != "done" for step in steps
        ):
            return False
        try:
            state = collect_evidence_state(flow_id=flow_id)
        except Exception:
            logger.exception("completion drain: flow evidence lookup failed for {}", flow_id)
            return False
        if state is None or state.is_blocking():
            return False
    return True


async def _terminal_flow_hints(session_id: str, items: list[Any]) -> list[str]:
    """Advisory finish hints for drained flows whose steps are all done."""
    flow_ids = _drained_flow_ids(items)
    if not flow_ids:
        return []
    try:
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    except Exception:
        logger.exception("completion drain: taskflow hint imports failed; skipping")
        return []
    hints: list[str] = []
    for flow_id in flow_ids:
        try:
            flow = await taskflow_store.get_flow(flow_id, session_id)
        except Exception:
            logger.exception("completion drain: terminal flow lookup failed for {}", flow_id)
            continue
        if not flow:
            continue
        status = str(flow.get("status") or "").strip()
        if status in ("done", "failed", "cancelled"):
            continue
        steps = list((flow.get("state") or {}).get("steps") or [])
        if not steps or any(
            not isinstance(step, dict) or str(step.get("status") or "") != "done" for step in steps
        ):
            continue
        hint = (
            f"[TaskFlow] flow_id={flow_id} has all steps done; "
            "call taskflow(action='finish') to close the flow."
        )
        if hint not in hints:
            hints.append(hint)
    return hints


async def _manual_checkpoint_hints(session_id: str, items: list[Any]) -> list[str]:
    """Hints for drained flows whose READY steps await manual dispatch.

    Fail-open: a missing store, unknown flow, or read error just yields no
    hint; the completion carriers themselves are still injected.
    """
    flow_ids = _drained_flow_ids(items)
    if not flow_ids:
        return []
    try:
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store
        from agent.tools.taskflow.tools._shared import manual_dispatch_checkpoint_hint
    except Exception:
        logger.exception("completion drain: taskflow hint imports failed; skipping")
        return []
    hints: list[str] = []
    for flow_id in flow_ids:
        try:
            flow = await taskflow_store.get_flow(flow_id, session_id)
            steps = ((flow or {}).get("state") or {}).get("steps") or []
            hint = manual_dispatch_checkpoint_hint(steps) if isinstance(steps, list) else ""
        except Exception:
            logger.exception("completion drain: manual checkpoint lookup failed for {}", flow_id)
            continue
        if hint and hint not in hints:
            hints.append(hint)
    return hints


def _backflow_shared_memory() -> None:
    """Reconcile the shared memory store around a subagent completion.

    Parent and children share one process-wide ``MemoryStore`` over the SQLite
    store, so a child's writes are already durable. What can drift is the
    parent's in-memory view (live entries + frozen snapshot); reloading it makes
    the child's writes visible to the parent turn. There is nothing to persist:
    SQLite is the source of truth, so a reload cannot clobber a concurrent
    writer (the old save-back could).

    Never raises: a completion carrier must still reach the parent turn even
    when memory I/O fails.
    """
    try:
        from agent.tools.memory import memory_store

        memory_store.load_from_store()
        logger.debug(
            "completion drain: memory backflow reconciled (memory={} entries, user={} entries)",
            len(memory_store.memory_entries),
            len(memory_store.user_entries),
        )
    except Exception:
        logger.exception("completion drain: memory backflow failed; continuing")


class SubagentCompletionDrainMiddleware(AgentMiddleware):
    """Inject queued subagent-completion steering messages before a model call.

    Registered in ``agent/core.py`` immediately AFTER ``ToolCallNormalize`` so
    the injected messages bypass the sanitize rewrite on the injection turn.
    The programmatic verification gate is flow-aware: a fully-done TaskFlow's
    passing verification evidence (recorded under its child sessions) satisfies
    it; otherwise the parent-session evidence check still applies.
    """

    async def abefore_model(self, state, runtime=None):
        """Drain the session queue; return ``{"messages": [...]}`` or ``None``.

        ``item.message`` is the rebuilt task-4 carrier ``HumanMessage`` carrying
        proper completion metadata — injected directly, never reconstructed.
        """
        try:
            # Lazy: agent.tools.subagent imports agent.middlewares at import time,
            # so a top-level import here would close the middlewares/tools cycle.
            from agent.tools.subagent.announce.steering_queue import drain, rehydrate

            key = ""
            if isinstance(state, dict):
                key = state.get("session_id") or ""
            if not str(key).strip():
                logger.debug("completion drain: no session_id in state; skipping")
                return None
            await rehydrate(key)
            items = await drain(key)
            if not items:
                return None
            _backflow_shared_memory()
            logger.info(
                "completion drain: injecting {} subagent completion message(s) into session {}",
                len(items),
                key,
            )
            # Completion carriers are DoneClaims, not verified results: when the
            # session/flow has no passing verification evidence, append the gate.
            # A completed TaskFlow's verification evidence lives under its child
            # sessions, so check flow scope before falling back to the parent.
            messages = [item.message for item in items]
            flow_verified = await _drained_flows_have_passing_evidence(str(key), items)
            if not flow_verified and _completion_gate_violated(str(key)):
                messages.append(
                    HumanMessage(content=_VERIFICATION_GATE_MESSAGE, metadata=dict(_GATE_METADATA))
                )
            for hint in await _manual_checkpoint_hints(str(key), items):
                messages.append(HumanMessage(content=hint, metadata=dict(_GATE_METADATA)))
            for hint in await _terminal_flow_hints(str(key), items):
                messages.append(HumanMessage(content=hint, metadata=dict(_GATE_METADATA)))
            return {"messages": messages}
        except Exception:
            logger.exception("completion drain failed; continuing turn without injection")
            return None

    def before_model(self, state, runtime=None):
        """Sync best-effort path (production main agent streams async-only)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            try:
                return run_async(self.abefore_model(state, runtime), timeout=None)
            except Exception:
                logger.exception("completion drain (sync) failed; continuing without injection")
                return None
        logger.debug("completion drain: running loop detected; async-only path skips")
        return None
