"""Shell-write accounting (the shell blind spot in the evidence ledger)."""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from runtime.session.scope import SessionScope

#: Last observed (mtime_ns, size) per session + path, so repeated terminal
#: commands against an unchanged diff do not append duplicate ``stale`` rows.
#: In-memory only and torn down with the session scope; a restart re-marks once.
_LAST_SHELL_WRITES: SessionScope[dict[str, tuple[int, int]]] = SessionScope("terminal.shell_writes")


def _record_shell_writes(session_id: str) -> None:
    """Account for files a shell command changed (the shell blind spot).

    ``terminal``/``python_repl`` write through routes the file tools never see:
    no write license, no revision CAS and — before this — no ledger row, so the
    session's evidence rows carried an EMPTY ``modified_files`` and a peer's
    "passing" row stayed green after the shell broke it. The pre-command state
    is already in the shadow store (``ensure_checkpoint``), so one diff names
    every path the command touched, content-compared (a ``touch -d`` cannot
    fake it). Fail-open throughout: accounting never fails the command.
    """
    session = (session_id or "").strip()
    if not session:
        return
    try:
        from agent.tools.pub_base.evidence_recorder import mark_evidence_stale
        from agent.tools.pub_base.path_utils import session_workspace_root
        from agent.tools.pub_base.shadow_git import diff_changed_paths

        root = session_workspace_root(session)
        if root is None:
            return
        changed = [str(root / item) for item in diff_changed_paths(root)]
        with _LAST_SHELL_WRITES.guarded():
            seen = _LAST_SHELL_WRITES.setdefault(session, {})
            # Drop paths that left the diff so a later re-change is accounted again.
            for stale_key in set(seen) - set(changed):
                seen.pop(stale_key, None)
            for path_text in changed:
                try:
                    stat = Path(path_text).stat()
                    fingerprint = (stat.st_mtime_ns, stat.st_size)
                except OSError:
                    fingerprint = None
                if fingerprint is not None and seen.get(path_text) == fingerprint:
                    continue
                if fingerprint is not None:
                    seen[path_text] = fingerprint
                mark_evidence_stale(path_text, session)
    except Exception as exc:  # noqa: BLE001 - never fail the command over bookkeeping
        logger.debug("shell write accounting skipped: {}", exc)
