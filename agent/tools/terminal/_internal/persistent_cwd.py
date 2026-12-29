"""Per-session cwd/export persistence around each shell spawn."""

from __future__ import annotations

from pathlib import Path


def _terminal_state_files(session_id: str) -> tuple[Path, Path] | None:
    """The per-session cwd/env state files, or ``None`` when recovery is off.

    The pair lives in the session's own ``SESSIONS_DIR`` tree (the same private
    surface the sandbox already allows a command to write), so a session's
    persistent terminal state dies with the session. An unsafe/empty session
    id turns the feature off entirely — nothing is ever written outside
    ``SESSIONS_DIR``.
    """
    from config import SESSIONS_DIR
    from config.path import is_safe_session_segment

    if not session_id or not is_safe_session_segment(session_id):
        return None
    directory = Path(SESSIONS_DIR) / session_id / "terminal-state"
    return directory / "env", directory / "cwd"


def _wrap_persistent_shell(cmd_str: str, session_id: str) -> str:
    """Restore the previous command's cwd + exported env around *cmd_str*.

    The local terminal spawns a fresh shell per call, so ``cd``/``export``/
    ``source .venv/bin/activate`` evaporated between calls (the eval harness's
    DockerBridge already solves this inside containers with a state file; this
    is the same mechanism for the local path). The wrapper restores, runs,
    captures ``pwd`` + ``export -p``, and preserves the exit code. POSIX sh and
    Git Bash only — a cmd.exe spawn (the Windows AppContainer shell) cannot run
    it, so callers on Windows pass the flag accordingly. Failure to persist is
    silent (``2>/dev/null`` everywhere): a broken state file degrades to the
    historical fresh-shell behaviour, never to a failed command.
    """
    state = _terminal_state_files(session_id)
    if state is None:
        return cmd_str
    import shlex

    env_file, cwd_file = (shlex.quote(str(path)) for path in state)
    mkdir = f"mkdir -p {shlex.quote(str(state[0].parent))} 2>/dev/null"
    return (
        "set +e\n"
        f"{mkdir}\n"
        f"if [ -f {env_file} ]; then . {env_file} >/dev/null 2>&1; fi\n"
        f'__sherry_cwd="$(cat {cwd_file} 2>/dev/null || true)"\n'
        f'if [ -n "$__sherry_cwd" ] && cd "$__sherry_cwd" 2>/dev/null; then :; '
        f"else true; fi\n"
        f"{cmd_str}\n"
        "__sherry_rc=$?\n"
        f"pwd > {cwd_file} 2>/dev/null\n"
        f"export -p > {env_file} 2>/dev/null\n"
        "exit $__sherry_rc\n"
    )
