"""Shell-write accounting (the shell blind spot in the evidence ledger)."""

from __future__ import annotations

from loguru import logger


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
        for relative in diff_changed_paths(root):
            mark_evidence_stale(str(root / relative), session)
    except Exception as exc:  # noqa: BLE001 - never fail the command over bookkeeping
        logger.debug("shell write accounting skipped: {}", exc)
