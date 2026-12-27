"""Single sync subprocess spawn point for the terminal tool.

Extracted from ``SafeShellTool`` so fd-direct stdout, explicit encoding,
timeout/kill-and-reap and network-deny hinting live in one cohesive module
rather than inside the god tool. ``subprocess`` is imported at module level so
tests patching ``terminal.core.subprocess`` (the same module object) still bind.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.tools import ToolException
from loguru import logger

from agent.security.terminal_output import strip_control_sequences
from agent.tools.pub_base.process_reap import kill_process_tree
from agent.tools.pub_base.sandbox import NetworkPolicy, read_network_policy
from agent.tools.pub_base.shell_resolver import resolve_windows_bash
from agent.tools.pub_base.stdout_fd import (
    discard_stdout_tmp,
    open_stdout_tmp,
    read_or_evict_output,
)
from config import ROOT_DIR
from pub.func.transcript_repair import EMPTY_TOOL_RESULT
from .command_policy import _is_network_failure
from .constants import TERMINAL_TIMEOUT
from .spawn import _discard_after_kill, _process_group_kwargs, _read_partial_stdout


def error_detail(exc: BaseException) -> str:
    """A human-readable error string; never an empty ``Error: ``.

    Some OS-level failures (``OSError()`` with no args, a bare ``RuntimeError``)
    stringify to nothing. The old ``f"Error: {e}"`` then reached the agent as a
    contentless error, which it retried until ToolGuardrails blocked the tool
    (measured 2026-12-14: a subagent could not run even ``echo hello`` and had
    no clue why). Include the exception type so the next failure is diagnosable.
    """
    detail = str(exc).strip()
    return detail or f"{type(exc).__name__} (no message)"


def with_network_deny_hint(
    output: str,
    *,
    sandboxed: bool,
    policy_reader: Callable[[], NetworkPolicy] = read_network_policy,
) -> str:
    """Append the SANDBOX_NETWORK=deny explanation to a sandboxed network failure."""
    if not sandboxed:
        return output
    try:
        if policy_reader() is NetworkPolicy.DENY:
            hint = "network disabled by SANDBOX_NETWORK=deny"
            return output if hint in output else f"{output}\n{hint}"
    except Exception:  # noqa: BLE001 - hint is advisory only
        logger.debug("terminal: network policy hint lookup failed", exc_info=True)
    return output


def execute_sync(
    argv: str | list[str],
    *,
    shell: bool,
    env: dict[str, str] | None,
    encoding: str,
    cwd: str | None = None,
    session_id: str = "",
    timeout: int = TERMINAL_TIMEOUT,
    command_text: str = "",
    sandboxed: bool = False,
    bash_resolver: Callable[[], str | None] = resolve_windows_bash,
    network_policy_reader: Callable[[], NetworkPolicy] = read_network_policy,
) -> str:
    """Single sync spawn point: Popen with explicit encoding + timeout.

    ``shell=True`` only for the string fallback path; the sandboxed path
    execs a list (no shell kwarg at all).
    """
    proc: subprocess.Popen[str] | None = None
    tmp_path: Path | None = None
    tmp_handle: Any = None
    try:
        # stdout (stderr merged into it, exactly as before) goes to a FILE,
        # not a pipe: the kernel writes the child's output to disk, so this
        # process never holds the payload on its heap. A pipe also meant the
        # parent had to drain it to EOF — with a file that dependency is
        # gone, so a timeout can simply kill and reap.
        tmp_path, tmp_handle = open_stdout_tmp(session_id)
        if shell:
            # The terminal tool exists to run shell commands: this is the
            # unsandboxed fallback path (SANDBOX_POLICY=off or no OS
            # backend), and every call is gated by the HITL approval /
            # dangerous-command policy upstream of this spawn point.
            #
            # Git Bash first when it exists (Windows): the tool promises a
            # POSIX shell, and cmd.exe would quietly change what `&`, `&&`,
            # `$()` and `2>&1` mean. POSIX hosts get None here and keep the
            # platform shell.
            bash_exe = bash_resolver()
            if bash_exe:
                # the Git Bash path always carries the joined command string
                assert isinstance(argv, str)
                proc = subprocess.Popen(
                    [bash_exe, "-c", argv],
                    stdout=tmp_handle,
                    stderr=subprocess.STDOUT,
                    cwd=cwd,
                    env=env,
                    **_process_group_kwargs(),
                )
            else:
                proc = subprocess.Popen(
                    argv,
                    shell=True,  # nosec B602
                    stdout=tmp_handle,
                    stderr=subprocess.STDOUT,
                    cwd=cwd,
                    env=env,
                    **_process_group_kwargs(),
                )
        else:
            proc = subprocess.Popen(
                argv,
                stdout=tmp_handle,
                stderr=subprocess.STDOUT,
                cwd=cwd or str(ROOT_DIR),
                env=env,
                **_process_group_kwargs(),
            )
        # The child holds its own descriptor; drop ours so the file is
        # complete the moment the child exits.
        tmp_handle.close()
        tmp_handle = None
        # every branch above assigns the child
        assert proc is not None
        proc.wait(timeout=timeout)
        # A TUI/progress command emits ANSI escapes and cursor reports
        # that say nothing to a reader but cost context (and carry an
        # injection surface of their own).
        output = strip_control_sequences(
            read_or_evict_output(tmp_path, session_id, encoding, evict_prefix="terminal-")
        )
        tmp_path = None  # read or evicted: nothing left to clean
        if not output:
            output = EMPTY_TOOL_RESULT
        returncode = proc.returncode or 0
        if returncode != 0:
            output = f"Exit code {returncode}\n{output}"
            if _is_network_failure(command_text or argv, returncode):
                raise ToolException(
                    with_network_deny_hint(
                        output, sandboxed=sandboxed, policy_reader=network_policy_reader
                    )
                )
            return output
        return output
    except subprocess.TimeoutExpired:
        # Bounded cleanup: kill, then wait with a deadline. The output the
        # command already produced is READ before the tmp file is discarded
        # — a timeout used to throw those bytes away, which made a 28 s
        # test run report nothing at all.
        if proc:
            kill_process_tree(proc)
        partial = _read_partial_stdout(tmp_path)
        _discard_after_kill(tmp_handle, tmp_path)
        logger.warning(
            "terminal command timed out after {}s: {}",
            timeout,
            str(argv)[:120],
        )
        message = (
            f"Terminal command timed out after {timeout} seconds. "
            "The command was forcibly terminated. Please try a simpler command."
        )
        if partial:
            message += f"\n\nPartial output before the timeout ({len(partial)} chars):\n\n{partial}"
        return message
    except ToolException:
        # The network-status bridge: let the error surface to
        # ``handle_tool_error`` (ToolMessage(status="error")), not the
        # generic text-returning Exception branch below.
        discard_stdout_tmp(tmp_handle, tmp_path)
        raise
    except Exception as e:
        discard_stdout_tmp(tmp_handle, tmp_path)
        logger.warning("terminal command failed: {!r}", argv[:1], exc_info=True)
        return f"Error: {error_detail(e)}"
