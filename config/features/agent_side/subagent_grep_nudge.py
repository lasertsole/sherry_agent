"""Subagent grep nudge: shell text search gets a code-intel hint (advisory)."""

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
    """Advisory-only; the terminal call is never blocked.

    enabled=False rolls the whole feature back (the instance stays in the chain,
    so traversal order is unchanged). warn_on_rg=False only suppresses the grep
    hint, letting rg through.
    """

    enabled: bool
    warn_on_rg: bool


SUBAGENT_GREP_NUDGE: SubagentGrepNudgeConfig = {
    "enabled": _bool_env(os.environ, "SUBAGENT_GREP_NUDGE", True),
    "warn_on_rg": _bool_env(os.environ, "SUBAGENT_GREP_NUDGE_RG", True),
}
