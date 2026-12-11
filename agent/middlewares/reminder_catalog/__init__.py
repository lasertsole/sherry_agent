"""Reminder catalogue: the dynamic ``<system-reminder>`` injection layer.

Importing this package registers the default sources (``plan_mode_block``,
``todo_block``, ``taskflow_status``, ``worktree_drift``, ``boulder_status``,
``continuity_context``, ``project_instructions``, ``project_dir_notice``,
``lsp_diagnostics``, ``memory_recall``, ``current_time``) and exposes the
middleware that injects them. ``TaskIntent`` / todo-continuation /
workspace-notice keep their own injection paths — the catalogue is an overlay,
and a middleware that never registers keeps working exactly as before.
"""

from .core import (
    ReminderChannel as ReminderChannel,
    ReminderSource as ReminderSource,
    always_active as always_active,
    clear_session as clear_session,
    register as register,
    registered_sources as registered_sources,
    resolve_injections as resolve_injections,
)
from .dynamic import (
    DynamicReminderMiddleware as DynamicReminderMiddleware,
    build_reminder_snapshot as build_reminder_snapshot,
    commit_reminder_snapshot as commit_reminder_snapshot,
    reset_session as reset_session,
)
from .sources import register_default_sources as _register_default_sources

_register_default_sources()

__all__ = [
    "DynamicReminderMiddleware",
    "build_reminder_snapshot",
    "commit_reminder_snapshot",
    "ReminderChannel",
    "ReminderSource",
    "always_active",
    "clear_session",
    "register",
    "registered_sources",
    "reset_session",
    "resolve_injections",
]
