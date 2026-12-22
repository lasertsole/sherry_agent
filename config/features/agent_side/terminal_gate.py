"""Terminal gate: block shell grep and terminal file writes (both chains)."""

import os
from collections.abc import Mapping
from typing import TypedDict


def _bool_env(env: Mapping[str, str], key: str, default: bool) -> bool:
    """Read a boolean env override; unset/blank falls back to *default*."""
    raw = str(env.get(key, "")).strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


class TerminalGateConfig(TypedDict):
    """Terminal gate (both chains): refuse grep and terminal file writes.

    ``enabled=False`` disables the grep gate (the terminal command still runs).
    ``terminal_write_gate_enabled=False`` keeps only the grep gate and lets
    file-write commands through.
    """

    enabled: bool
    terminal_write_gate_enabled: bool


TERMINAL_GATE: TerminalGateConfig = {
    "enabled": _bool_env(
        os.environ,
        "TERMINAL_GATE",
        _bool_env(os.environ, "SUBAGENT_GREP_NUDGE", True),
    ),
    "terminal_write_gate_enabled": True,
}
