"""Internal constants shared by the desktop tool family."""

from __future__ import annotations

#: Desktop control must stay with the main agent; subagents never inherit it.
MAIN_ONLY = {
    "scope": "main_only",
    "concurrent_safe": False,
    "idempotent": False,
    "compactable": True,
    "prune_summary": "desktop",
    "delegation_pressure": "exclude",
}

__all__ = ["MAIN_ONLY"]
