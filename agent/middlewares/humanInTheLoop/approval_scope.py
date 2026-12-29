"""Operator scope for persistent tool approvals (P2-2).

Approval decisions belong to a human operator: an approval made by operator A
never authorizes operator B. Sherry's WebSocket transport carries no
authenticated user identity, so the HITL layer uses the **session identity** as
the operator-scope equivalent; a transport that does know the human (a channel
adapter, a future authenticated gateway) can set an explicit operator with
:func:`operator_scope`.

A turn whose triggering message is a *system injection* (cron / heartbeat /
subagent-completion carrier — ``metadata.internal`` truthy or
``metadata.origin == "cron"``) has **no operator**: nobody is present to answer
an approval prompt, so approval-requiring gates are auto-denied instead of
suspending the graph indefinitely.

Steering injections are different: ``task_intent`` / ``task_intent_router``
append a human-role reminder AFTER the real user message. They do not trigger
a turn of their own, so a trailing reminder must not make an interactive turn
look headless and auto-deny the tool calls the user is present to approve.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

from pub.func.message.system_reminder import is_system_reminder
from pub.func.message.workspace_notice import is_workspace_notice

# ContextVar default sentinel: distinguishes "no scope was ever set" (fall back
# to turn/session resolution) from an explicit ``None`` scope (no operator).
_UNSET: object = object()

_operator_var: ContextVar[object] = ContextVar("hitl_tool_approval_operator", default=_UNSET)

NO_OPERATOR_MESSAGE = "No human operator is present to approve this action, so it was auto-denied."

# Steering carriers appended after a real user message (task_intent first-arm /
# re-arm reminders, task_intent_router notices). They share the human role but
# never TRIGGER a turn, so they must be transparent to operator resolution.
_STEERING_ORIGINS = frozenset({"task_intent", "task_intent_router"})


def _is_steering_injection(message: Any) -> bool:
    """True for a post-user steering reminder, not a user-authored turn."""
    meta = getattr(message, "metadata", None) or {}
    if not isinstance(meta, dict):
        return False
    return str(meta.get("origin") or "").strip() in _STEERING_ORIGINS


def set_operator(operator: str | None) -> Token[object]:
    """Set the active approval operator (``None`` = explicitly nobody present).

    Returns the context token for :func:`reset_operator`.
    """
    return _operator_var.set(operator)


def reset_operator(token: Token[object]) -> None:
    """Restore the approval operator that was active before :func:`set_operator`."""
    _operator_var.reset(token)


def current_operator() -> str | None:
    """Return the explicitly scoped operator, or ``None`` when no scope is set."""
    value = _operator_var.get()
    if value is _UNSET:
        return None
    return value if isinstance(value, str) else None


def no_operator_in_scope() -> bool:
    """True when a scope IS set and it names nobody (a headless turn).

    Distinct from :func:`current_operator` returning ``None``: NO scope at all
    means the caller runs outside the HITL wrap (a unit test, an auxiliary
    graph, a tool invoked directly), and those paths must keep the old
    suspend-and-wait behaviour. Only an explicit empty scope — which the HITL
    middleware sets for a cron / auto-turn / subagent-carrier turn — means
    "nobody can answer", and a tool that would suspend must refuse instead.
    """
    value = _operator_var.get()
    return value is not _UNSET and not isinstance(value, str)


@contextmanager
def operator_scope(operator: str | None) -> Iterator[None]:
    """Run a block with *operator* as the active approval scope."""
    token = set_operator(operator)
    try:
        yield
    finally:
        reset_operator(token)


def _is_headless_turn(state: Mapping[str, Any]) -> bool:
    """True when the turn's triggering message is a system injection.

    Only the **last** human message decides: a later real user message makes
    the turn human-driven again even if an internal injection preceded it.

    Non-triggering injections are skipped: workspace notices, catalog reminders
    and task-intent steering are human messages by role (the injected carriers
    share that role) but none of them TRIGGER anything — when one lands at the
    very end of a transcript it must not turn the turn headless and auto-deny
    approvals that a real user message (further back) would have prompted for.
    """
    messages = state.get("messages") or []
    for msg in reversed(messages):
        if getattr(msg, "type", "") != "human":
            continue
        if is_workspace_notice(msg) or is_system_reminder(msg) or _is_steering_injection(msg):
            continue
        meta = getattr(msg, "metadata", None) or {}
        if str(meta.get("origin") or "").strip() == "cron":
            return True
        return bool(meta.get("internal"))
    return False


def resolve_turn_operator(state: Mapping[str, Any], session_id: str = "default") -> str | None:
    """Resolve the approval operator for *state* (``None`` = nobody present).

    Priority: an explicitly scoped operator (ContextVar) wins; then a headless
    system-injected turn resolves to ``None``; otherwise the session identity
    is the operator-scope equivalent used for isolation.
    """
    scoped = _operator_var.get()
    if scoped is not _UNSET:
        return scoped if isinstance(scoped, str) else None
    if _is_headless_turn(state):
        return None
    return session_id.strip() or "default"
