"""Default tool-result injectors."""

from __future__ import annotations

from .core import ToolResultInjector, register
from .injectors import build_hook_context, build_multi_file_patch_hint

__all__ = ["register_default_injectors"]


def register_default_injectors() -> None:
    """Register the default injectors (idempotent — re-register replaces)."""
    register(
        ToolResultInjector(
            injector_id="hook_context",
            builder=build_hook_context,
            priority=60,
            tools_filter=None,
            only_if_changed=True,
        )
    )
    register(
        ToolResultInjector(
            injector_id="multi_file_patch_hint",
            builder=build_multi_file_patch_hint,
            priority=55,
            tools_filter=frozenset({"patch_file"}),
            only_if_changed=False,
        )
    )
