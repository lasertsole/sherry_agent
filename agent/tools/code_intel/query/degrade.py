"""Best-effort content search fallback for :meth:`CodeQuery.explore`.

When the symbol index has no match, a plain-text ripgrep sweep can still
surface real ``file:line`` hits for the query. This module is strictly
fail-open: a missing/broken binary, a timeout, or an unexpected exit code
yields an empty list rather than an exception for the caller.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from agent.tools.pub_base.rg_resolver import resolve_rg


def rg_content_hits(pattern: str, root: str | Path, limit: int = 20) -> list[str]:
    """Return up to *limit* ``file:line:content`` lines matching *pattern*.

    Fail-open: ripgrep's ``rc=1`` means "no hits" and is treated as a normal
    empty result; a missing binary, timeout, or any other return code returns
    ``[]``. No exception ever reaches the caller.
    """
    try:
        rg = resolve_rg()
        if rg is None:
            return []
        completed = subprocess.run(
            [
                rg,
                "--hidden",
                "--no-ignore",
                "-g",
                "!.git",
                "-n",
                "-m",
                str(limit),
                "--no-heading",
                pattern,
                str(root),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:  # noqa: BLE001 - fail-open, never raise to the caller
        return []
    if completed.returncode not in (0, 1):
        return []
    return [line for line in completed.stdout.splitlines() if line]
