"""Grep gate: block shell grep while ripgrep is available; degrade when it is not."""

import os
from collections.abc import Mapping
from typing import TypedDict


def _bool_env(env: Mapping[str, str], key: str, default: bool) -> bool:
    """Read a boolean env override; unset/blank falls back to *default*."""
    raw = str(env.get(key, "")).strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


class SubagentGrepNudgeConfig(TypedDict):
    """Grep gate (both chains): refuse grep calls while rg is usable.

    enabled=False rolls the gate back to pass-through (the instance stays in
    the chain, so traversal order is unchanged).
    """

    enabled: bool


SUBAGENT_GREP_NUDGE: SubagentGrepNudgeConfig = {
    "enabled": _bool_env(os.environ, "SUBAGENT_GREP_NUDGE", True),
}
