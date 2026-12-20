"""Child-environment and process-spawn helpers for the terminal tool."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from loguru import logger

from agent.tools.pub_base.stdout_fd import discard_stdout_tmp
from .constants import (
    TERMINAL_MAX_TIMEOUT,
    TERMINAL_TIMEOUT,
    _MSYS_HOLDER_TOKENS,
    _PARTIAL_OUTPUT_CHARS,
    _PARTIAL_OUTPUT_HALF,
)


def _process_group_kwargs() -> dict[str, Any]:
    """Make the child a process-group leader so a tree kill cannot escape.

    POSIX uses ``start_new_session`` (the PID becomes the PGID); Windows uses a
    new process group, which ``taskkill /T`` walks. The background path also
    records the PGID for the eventual session-cleanup kill.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _resolve_timeout(requested: int | None) -> int:
    """The effective per-call timeout: defaulted, clamped, never nonsense.

    ``None``/0/negative falls back to ``TERMINAL_TIMEOUT`` (120 s unless the
    ``TERMINAL_DEFAULT_TIMEOUT_SECONDS`` env override says otherwise);
    anything larger is clamped to ``TERMINAL_MAX_TIMEOUT`` so a bad number can
    never park a turn for hours.
    """
    if requested is None or requested <= 0:
        return TERMINAL_TIMEOUT
    return min(int(requested), TERMINAL_MAX_TIMEOUT)


#: Characters of a timed-out command's output that come back with the timeout
#: report (head + tail around a truncation marker). The fd-direct-write design
#: means the bytes are already on disk — reading a bounded slice of them costs
#: nothing on the heap and is the difference between "the 28 seconds of test


def _read_partial_stdout(tmp_path: Path | None) -> str:
    """The head+tail slice a timed-out command already wrote to its tmp file.

    Fail-open: a missing/unreadable file answers an empty string. The slice is
    character-bounded (the decode is errors="replace"), so even a multi-gigabyte
    log costs one bounded read.
    """
    if tmp_path is None:
        return ""
    try:
        text = tmp_path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return ""
    if len(text) <= _PARTIAL_OUTPUT_CHARS:
        return text
    return text[:_PARTIAL_OUTPUT_HALF] + "\n... [truncated] ...\n" + text[-_PARTIAL_OUTPUT_HALF:]


def _kill_tmp_holders(tmp_path: Path | None) -> None:
    """Kill a process that still holds a killed command's stdout file.

    ``taskkill /T`` has a race with MSYS fork chains: the grandchild that
    actually carries the inherited stdout handle (a ``sleep`` inside the
    persistent-cwd wrapper, say) can be missed when its intermediate parent
    dies first, and the orphan then keeps the tmp file — and itself — alive
    until its own end. The sweep names the holder directly (``open_files``)
    and kills it, so the discard retry lands.

    The scan is bounded to the MSYS process family on purpose: the leak class
    IS the fork-inherited handle, and a plain (non-MSYS) grandchild is killed
    reliably by ``taskkill /T``. Checking ``open_files`` on every process on
    the host costs seconds; checking it on the handful of bash/sleep/sh
    processes costs milliseconds. The tmp path is session-scoped and freshly
    created — any holder is part of the command this call spawned.
    """
    if tmp_path is None:
        return
    try:
        import psutil

        target = str(tmp_path)
        me = os.getpid()
        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").lower()
            if proc.pid == me or not any(token in name for token in _MSYS_HOLDER_TOKENS):
                continue
            try:
                files = proc.open_files()
            except Exception:  # noqa: BLE001 - access denied / gone mid-scan
                continue
            if any(f.path == target for f in files):
                try:
                    proc.kill()
                except Exception as exc:
                    logger.debug("could not kill tmp-file holder pid={}: {}", proc.pid, exc)
    except Exception:  # noqa: BLE001 - best-effort cleanup
        logger.debug("tmp holder sweep skipped", exc_info=True)


def _discard_after_kill(tmp_handle: Any, tmp_path: Path | None) -> None:
    """Discard the fd output file, breaking a surviving handle's grip if needed.

    The plain discard covers the common case (the tree kill released every
    handle). Only when the file SURVIVES the first unlink — the ``taskkill /T``
    MSYS race left an orphan holding the inherited stdout fd — is the expensive
    holder sweep (a psutil pass over every process) worth paying, followed by
    one retry.
    """
    discard_stdout_tmp(tmp_handle, tmp_path)
    if tmp_path is not None and tmp_path.exists():
        _kill_tmp_holders(tmp_path)
        discard_stdout_tmp(None, tmp_path)
