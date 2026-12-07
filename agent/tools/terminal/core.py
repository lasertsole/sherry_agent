"""Terminal tool with sandbox, blacklist, timeout, and env scrubbing.

Sandbox-hardening additions (see wiki/sandbox/README.md):

- ``SafeShellInput``: the LLM-facing schema (``commands`` /
  ``run_in_background`` / ``timeout``), wired as ``args_schema`` so the model
  sees exactly this surface (frozen by
  ``tests/agent/tools/test_tool_schema_goldens.py``). The ``sandbox`` switch is
  deliberately NOT model-visible: the server owns the policy, so an LLM cannot
  turn its own sandbox off. ``_run``/``_arun`` keep the internal ``sandbox``
  parameter for server-side callers, guarded by scope/policy checks
  (``caller_scope != "main"`` + ``sandbox=False`` denied outright;
  ``SANDBOX_POLICY=required`` + ``sandbox=False`` denied).
- ``DANGEROUS_COMMAND_REGEX``: regex blacklist over the ``" && "``-joined
  command string (re.IGNORECASE), replacing the old element-exact substring
  set that let ``["echo ok", "rm -rf /"]`` slip through. On hit a
  ``ToolException`` is raised with the historical refusal message format
  (``handle_tool_error=True`` surfaces it as a tool error).
- env scrub: ``_child_env(session_id)`` reaches BOTH sync and async spawns,
  unconditionally (even for ``sandbox=False`` calls): ``scrub_env()`` plus
  ``SHERRY_SESSION_ID`` — the session tag a scripted skill uses to address the
  session-scoped artifact store (the background path inherits the same env).
- OS sandbox wrap: ``sandbox=True`` + policy != OFF + usable backend → the
  command is exec'd in list form via ``backend.wrap(backend.sandbox_shell(...))``.
  The backend owns the shell choice: ``/bin/sh -c`` on POSIX, ``cmd.exe /c`` on
  Windows while AppContainer is active (MSYS2/Git Bash cannot initialise inside
  an AppContainer), Git Bash (``resolve_windows_bash``, ``COMSPEC`` when no bash
  exists) when AppContainer is off. A backend ``None`` (platform without a
  backend / probe failure) degrades to the historical unsandboxed path;
  on the HITL path the degradation is approved BEFORE the tool runs
  (str join + ``shell=True`` / ``create_subprocess_shell``) with ONLY
  ``env=`` added, plus one loguru warning line for the AUTO degrade.
- REQUIRED + unavailable backend: ``get_backend``'s RuntimeError is wrapped
  into a ``ToolException`` so ``handle_tool_error=True`` surfaces it.
- fd-direct-write stdout: BOTH spawn sites point the child's stdout at a FILE
  (``.sherry-tmp-stdout-*.log`` in the session dir, stderr merged into it) and
  wait on the process instead of draining a pipe, so an oversized output never
  sits on the Python heap. Under ``TOOLS_TIMEOUTS["fd_write_threshold_bytes"]``
  the file is read whole and removed; at or above it the file moves into the
  session's ``evicted/`` directory and only a byte-bounded head/tail preview
  comes back (see ``pub/func/message/eviction.py::build_file_preview``).
"""

from __future__ import annotations

import locale
import asyncio
import os
from pathlib import Path
import re
import subprocess
import warnings
from typing import Any, ClassVar
from loguru import logger
from pydantic import BaseModel, Field, model_validator
from typing import override
from config import ROOT_DIR
from config.features import TERMINAL_BG, TOOLS_TIMEOUTS
from langchain_core.tools import BaseTool
from langchain_core.callbacks import CallbackManagerForToolRun, AsyncCallbackManagerForToolRun
from langchain_core.tools import ToolException

from agent.tools.pub_base import (
    SessionId,
    _extract_session_id,
    resolve_tool_session_id,
)
from agent.tools.pub_base.shadow_git import ensure_checkpoint
from pub.func.transcript_repair import EMPTY_TOOL_RESULT


from agent.tools.pub_base.env_scrub import scrub_env, strip_proxy_env
from agent.tools.pub_base.process_reap import akill_process_tree, kill_process_tree
from agent.tools.pub_base.shell_resolver import resolve_windows_bash
from agent.tools.pub_base.stdout_fd import (
    discard_stdout_tmp,
    open_stdout_tmp,
    read_or_evict_output,
)
from agent.security.terminal_output import strip_control_sequences
from agent.tools.pub_base.sandbox import (
    SandboxPolicy,
    get_backend,
    read_policy,
    with_own_session_root,
)
from agent.tools.pub_base.sandbox_guard import SandboxGuardMixin
from agent.tools.pub_base.schema_utils import class_or_instance_schema
from agent.tools.pub_base.evidence_recorder import record_verification_evidence

#: The calling session travels in the graph state (the same channel the file
#: tools use). The runnable-config lookup in ``_extract_session_id`` is empty in
#: production, so a tool that relied on it alone resolved against the process
#: root instead of the session's project directory (found by the live smoke).

# Bound to the feature registry (single source of truth); name preserved.
TERMINAL_TIMEOUT = TOOLS_TIMEOUTS["terminal_timeout_seconds"]
#: Ceiling for a per-call ``timeout`` (see ``_resolve_timeout``).
TERMINAL_MAX_TIMEOUT = TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]


def _child_env(session_id: str) -> dict[str, str]:
    """Scrubbed child environment, tagged with the session id.

    ``SHERRY_SESSION_ID`` is what lets a scripted skill address the
    session-scoped artifact store (``sherry-artifact://<session>/<name>``) and
    any other per-session resource; it is not a secret, so the scrubbed
    environment is the only base. Mirrors the user-hook spawn's contract.
    """
    env = scrub_env()
    if session_id:
        env["SHERRY_SESSION_ID"] = session_id
    return env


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
        for relative in diff_changed_paths(root):
            mark_evidence_stale(str(root / relative), session)
    except Exception as exc:  # noqa: BLE001 - never fail the command over bookkeeping
        logger.debug("shell write accounting skipped: {}", exc)


def _process_group_kwargs() -> dict[str, Any]:
    """Make the child a process-group leader so a tree kill cannot escape.

    POSIX uses ``start_new_session`` (the PID becomes the PGID); Windows uses a
    new process group, which ``taskkill /T`` walks. The background path also
    records the PGID for the eventual session-cleanup kill.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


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
#: output are GONE" and the model seeing where the run stopped.
_PARTIAL_OUTPUT_CHARS = 5000
_PARTIAL_OUTPUT_HALF = 2500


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
        import contextlib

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
                with contextlib.suppress(Exception):
                    proc.kill()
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


#: The MSYS/Git-Bash process family an inherited stdout handle can survive in.
_MSYS_HOLDER_TOKENS = ("bash", "sh.exe", "sleep", "dash", "zsh", "fish", "busybox")


def _should_auto_background(command: str) -> bool:
    """Whether a timed-out command is adopted into the background instead of killed.

    ZCode's rule, narrowed to this tool's reality: a command that produced a
    live process worth keeping (anything but a bare ``sleep`` — waiting IS its
    job, so there is nothing to preserve) and that is not empty. Everything
    else — servers, builds, test suites, watch mode — keeps running and its
    output stays readable through ``terminal_bg``.
    """
    cmd = command.strip().lower()
    if not cmd:
        return False
    if cmd.startswith("sleep "):
        return False
    return True


#: Commands whose non-zero exit is a NETWORK/tool failure, not an ordinary
#: local iteration signal. They raise ToolException so ToolGuardrails sees
#: ``ToolMessage(status="error")``; local commands keep returning their output
#: so the agent can read a failing test/compiler and fix it.
_NETWORK_COMMAND_HEADS = frozenset(
    {"curl", "wget", "http", "https", "ssh", "scp", "sftp", "ping", "dig", "nslookup"}
)
_GIT_NETWORK_SUBCOMMANDS = frozenset(
    {"clone", "fetch", "pull", "push", "ls-remote", "remote", "submodule"}
)
_SHELL_SEGMENT_RE = re.compile(r"&&|\|\||[;|\n]")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_GLOBAL_ARG_RE = re.compile(r"^(?:-C|-c|--git-dir|--work-tree)$")


def _command_text(command: str | list[str]) -> str:
    if isinstance(command, str):
        return command
    return " ".join(str(part) for part in command)


def _is_network_failure(command: str | list[str], exit_code: int) -> bool:
    """True when a non-zero command is a network probe worth counting as an error.

    A failing compiler/test is normal iteration and must return its output
    (status="success" from LangChain's perspective), while a failing
    curl/wget/git-remote is a dead probe that should feed ToolGuardrails'
    exact-failure counter. Shell operators split the line so ``cd x && curl ...``
    is recognized.
    """
    if exit_code == 0:
        return False
    for segment in _SHELL_SEGMENT_RE.split(_command_text(command)):
        tokens = segment.strip().split()
        while tokens:
            head = tokens[0]
            if _ENV_ASSIGN_RE.match(head):
                tokens = tokens[1:]
                continue
            if head in {"sudo", "command", "env", "nohup"}:
                tokens = tokens[1:]
                continue
            if head == "timeout":
                tokens = tokens[2:]
                continue
            break
        if not tokens:
            continue
        head = tokens[0].lower()
        if head in _NETWORK_COMMAND_HEADS:
            return True
        if head == "git":
            index = 1
            while index < len(tokens) and tokens[index].startswith("-"):
                if _GIT_GLOBAL_ARG_RE.match(tokens[index]):
                    index += 2
                else:
                    index += 1
            if index < len(tokens) and tokens[index].lower() in _GIT_NETWORK_SUBCOMMANDS:
                return True
    return False


#: Failure markers of a request that died THROUGH an inherited proxy. Measured
#: 2026-12-06: a host agent's loopback proxy answered a GitHub push with
#: ``gnutls_handshake() failed: The TLS connection was non-properly terminated``
#: while the same push succeeded with the proxy variables unset.
_PROXY_FAILURE_MARKERS = (
    "gnutls",
    "tls connection",
    "ssl",
    "proxy",
    "connect tunnel",
)
#: Proxy variables whose presence makes a retry worth attempting.
_PROXY_ENV_NAMES = ("http_proxy", "https_proxy", "all_proxy")


def _has_proxy_env(env: dict[str, str] | None) -> bool:
    """True when the child environment carries an HTTP(S) proxy setting."""
    if not env:
        return False
    lowered = {name.lower() for name in env}
    return any(name in lowered for name in _PROXY_ENV_NAMES)


def _is_git_network_command(command: str | list[str]) -> bool:
    """True for a ``git <network subcommand>`` call (any shell segment)."""
    for segment in _SHELL_SEGMENT_RE.split(_command_text(command)):
        tokens = segment.strip().split()
        while tokens:
            head = tokens[0]
            if _ENV_ASSIGN_RE.match(head):
                tokens = tokens[1:]
                continue
            if head in {"sudo", "command", "env", "nohup"}:
                tokens = tokens[1:]
                continue
            if head == "timeout":
                tokens = tokens[2:]
                continue
            break
        if not tokens or tokens[0].lower() != "git":
            continue
        index = 1
        while index < len(tokens) and tokens[index].startswith("-"):
            index += 2 if _GIT_GLOBAL_ARG_RE.match(tokens[index]) else 1
        if index < len(tokens) and tokens[index].lower() in _GIT_NETWORK_SUBCOMMANDS:
            return True
    return False


def _proxy_retry_worthy(
    command: str | list[str], env: dict[str, str] | None, failure_text: str
) -> bool:
    """A git network call failed through an inherited proxy: retry without it."""
    if not _is_git_network_command(command) or not _has_proxy_env(env):
        return False
    lowered = failure_text.lower()
    return any(marker in lowered for marker in _PROXY_FAILURE_MARKERS)


# Raised as a ToolException instead of returned, so handle_tool_error=True
# routes it through the error ToolMessage channel.
_BLOCKED_MESSAGE = "Blocked: unsafe command."

# HITL-gated commands: block outright (discard uncommitted work).
_HITL_DANGER_REGEX = re.compile(
    "|".join(
        [
            r"git\s+reset\s+--hard",
            r"git\s+checkout\s+(HEAD\s+)?--\s*\.",
            r"git\s+checkout\s+(HEAD\s+)?\.\s*$",
            r"git\s+checkout\s+HEAD\s+\.",
            r"git\s+restore\s+(\--staged\s+)?\.",
            r"git\s+restore\s+--source=HEAD\s+\.",
            r"git\s+clean\s+-[a-z]*fd",
        ]
    ),
    re.IGNORECASE,
)
_HITL_DANGER_MESSAGE = (
    "This command discards uncommitted changes in the working tree. "
    "Use write_file/patch_file to implement features instead of resetting."
)

# Sensitive-file access refusal: the model must go through read_file /
# external-path approval instead of reading credentials via shell.
_SENSITIVE_FILE_MESSAGE = (
    "Blocked: sensitive file access. Use the read_file tool so external paths go "
    "through the human approval gate instead of reading credentials or system "
    "files from the shell."
)

# Regex blacklist over the " && "-joined command string.
# Supersedes the old element-exact BLACKLIST set: "rm -rf /", "mkfs",
# "shutdown", "reboot" are all covered, plus the joined/chained variants the
# exact matcher missed (["echo ok", "rm -rf /"] was the defect).
DANGEROUS_COMMAND_REGEX = re.compile(
    "|".join(
        [
            r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-[a-z]*r)\s+[~-]?/?\s*$",
            r"rm\s+-[a-z]*r",
            r"mkfs",
            r"shutdown",
            r"reboot",
            # A separator only raises the bar for a RECURSIVE rm: `cd x && rm
            # -f docs/a.md` is ordinary cleanup, while `echo ok && rm -rf /`
            # stays blocked by the recursive alternative above and this one.
            r"(\||&&|;)\s*(rm\s+-[a-z]*r|shutdown|reboot|mkfs)",
        ]
    ),
    re.IGNORECASE,
)

# Sensitive-file regex list, matched case-insensitively against the
# joined command string after DANGEROUS_COMMAND_REGEX and before any spawn.
# This is a MITIGATION, not a barrier: renaming the reader (`dd`, `sed`,
# `python -c "open(...)"`, `$(< file)`), a variable, a shell glob, or a
# heredoc all bypass a literal regex. The real read barrier is the OS sandbox
# read-shield in sandbox_bwrap.py / sandbox_seatbelt.py.
_SENSITIVE_FILE_PATTERNS = [
    re.compile(
        r"\b(?:cat|head|tail|less|more)\s+.*?(/etc/(?:passwd|shadow|sudoers))\b", re.IGNORECASE
    ),
    re.compile(r"\b(?:cat|head|tail)\s+.*?\.env\b", re.IGNORECASE),
    re.compile(r"\bcp\s+.*?\.ssh/", re.IGNORECASE),
    re.compile(r"\bcurl\s+.*?-d\s+@.*?\.env\b", re.IGNORECASE),
    re.compile(r"\b(?:cat|head|tail)\s+.*?~/.ssh/", re.IGNORECASE),
    re.compile(r"\b(?:cat|head|tail)\s+.*?~/.aws/", re.IGNORECASE),
]


class SafeShellInput(BaseModel):
    """The LLM-facing terminal schema.

    ``commands`` reproduces ``langchain_community``'s ``ShellInput`` verbatim —
    the field text and the ``str -> [str]`` before-validator, which the HITL
    layer relies on reading ``args.get("commands")`` — because the model sees
    this schema and that package is archived.
    ``tests/agent/tools/test_tool_schema_goldens.py`` freezes the surface.

    The validator keeps upstream's warning text on purpose: three test modules
    filter on it by that exact string, and the migration's bar is an unchanged
    surface.
    """

    commands: str | list[str] = Field(
        ..., description="List of shell commands to run. Deserialized using json.loads"
    )

    #: Runtime-injected; excluded from the model-facing schema.
    session_id: SessionId = ""

    @model_validator(mode="before")
    @classmethod
    def _validate_commands(cls, values: Any) -> Any:
        """Wrap a bare string into a one-element list (upstream semantics)."""
        if isinstance(values, dict):
            commands = values.get("commands")
            if not isinstance(commands, list):
                values["commands"] = [commands]
            warnings.warn("The shell tool has no safeguards by default. Use at your own risk.")
        return values

    run_in_background: bool = Field(
        default=False,
        description=(
            "Run the command in the background and return immediately with a task id "
            "(the process keeps running; its output is captured to a file). Use "
            "terminal_bg(action='list') to see this session's tasks, "
            "terminal_bg(action='output', task_id=...) to read one's output, and "
            "terminal_bg(action='kill', task_id=...) to stop ONE task's process tree "
            "(the current turn and the session's other tasks keep running). "
            "You are notified when it exits. Good for servers, "
            "watchers, and anything longer than the timeout."
        ),
    )
    timeout: int | None = Field(
        default=None,
        description=(
            "Optional max execution time in seconds. "
            f"Defaults to {TERMINAL_TIMEOUT}s, max {TERMINAL_MAX_TIMEOUT}s. "
            "Use a longer value for compilation, installation, or long builds."
        ),
    )


class SafeShellTool(SandboxGuardMixin, BaseTool):
    """Run shell commands (sandbox-wrapped, session-scoped cwd).

    Re-based on ``BaseTool``: the former ``ShellTool`` parent came from the
    archived ``langchain-community`` and contributed nothing this tool did not
    already replace (its ``_run`` delegated to a ``BashProcess``, its ``process``
    / ``ask_human_input`` fields went unused). The model-facing surface is
    unchanged — pinned by ``tests/agent/tools/test_tool_schema_goldens.py``.
    """

    name: str = "terminal"
    # The DESCRIPTION deliberately stays upstream's sentence ("Run shell commands
    # on this Linux machine."): it is what the model has always been shown, and
    # the migration must not change the tool surface.
    description: str = "Run shell commands on this Linux machine."

    args_schema: type[BaseModel] = SafeShellInput

    #: CLASS-level ``SafeShellTool.tool_call_schema`` must keep working:
    #: langchain-core defines it as a bare instance ``@property``, so the
    #: descriptor synthesizes a throwaway instance and forwards to ``BaseTool``'s
    #: getter (which derives the schema from ``args_schema`` above).
    tool_call_schema: ClassVar[Any] = class_or_instance_schema(BaseTool)

    # Legacy fallback working directory. Commands now resolve their cwd from the
    # session (``_resolve_cwd``); this field is only consulted when no session is
    # in scope at all (e.g. a direct ``_run`` without state), where it defaults
    # to the repository root — the pre-project-binding behaviour.
    root_dir: str | None = None

    def __init__(self, root_dir: str | None = None):
        # root_dir defaults to None so the ClassVar schema descriptor can
        # synthesize a throwaway instance for class-level schema access.
        # Stored via direct field assignment: super.__init__ is ShellTool's
        # synthesized pydantic __init__, which has no root_dir parameter — passing
        # one as an extra kwarg would be dropped silently.
        super().__init__()
        self.root_dir = root_dir
        # Detect system encoding (Windows typically uses GBK/codepage 936)
        self._encoding = locale.getpreferredencoding() or "utf-8"
        #: ``streak_warn_after`` is tool-owned, not a ToolGuardrails special
        #: case: rerunning the same test command can be a legitimate edit/verify
        #: iteration, so terminal declares its own higher repeat threshold.
        self.metadata = {
            "scope": "both",
            "concurrent_safe": False,
            "compactable": True,
            "prune_summary": "terminal output",
            "delegation_pressure": "count",
            "idempotent": False,
            "side_effect_scope": "system",
            "streak_warn_after": 5,
            # The tool is not high-risk, but its command text is scanned for
            # high-risk keywords (rm -rf / credentials / …): the command, not
            # the tool, decides the risk.
            "high_risk": False,
            "scan_keywords": True,
        }

    # ── Guards & helpers ────────────────────────────────────────────────────

    def _resolve_cwd(self, session_id: str | None) -> str:
        """The working directory for one command: the session's project dir.

        Read per call (never cached): the tools are process-level singletons and
        a session can switch directories at a turn boundary. A session without a
        binding falls back to the process default (env → sherry.jsonc → repo
        root), so an unbound session behaves exactly as before the feature.
        With no session in scope at all (a direct ``_run`` call), the
        constructor's ``root_dir`` applies — ``build_terminal_tool`` pins it to
        the repository root.
        """
        if not session_id:
            return self.root_dir or str(ROOT_DIR)
        from runtime.session.project_dir import current_project_dir

        return str(current_project_dir(session_id))

    @staticmethod
    def _join_commands(commands: str | list[str]) -> str:
        """Normalize to the historical command string (" && " join for lists)."""
        if isinstance(commands, list):
            return " && ".join(commands)
        return commands

    @staticmethod
    def _check_dangerous(joined: str) -> None:
        """Raise on a dangerous command (regex over the joined string)."""
        if DANGEROUS_COMMAND_REGEX.search(joined):
            raise ToolException(_BLOCKED_MESSAGE)

    @staticmethod
    def _check_hitl_danger(joined: str) -> None:
        """Block commands that discard uncommitted work (git reset --hard etc.)."""
        if _HITL_DANGER_REGEX.search(joined):
            raise ToolException(_HITL_DANGER_MESSAGE)

    @staticmethod
    def _check_sensitive_file_access(joined: str) -> None:
        """Raise when the command string tries to read a sensitive file.

        Runs after :meth:`_check_dangerous` and before any spawn. This is a
        mitigation layer (literal regex), not a read barrier — see the
        ``_SENSITIVE_FILE_PATTERNS`` comment for the known bypasses; the OS
        sandbox read-shield is the actual barrier.
        """
        for pattern in _SENSITIVE_FILE_PATTERNS:
            if pattern.search(joined):
                raise ToolException(_SENSITIVE_FILE_MESSAGE)

    @staticmethod
    def _record_verification(
        command: str, result: str, run_manager: Any, *, sandboxed: bool | None = None
    ) -> str:
        """Record verification evidence for a finished command, then return the result.

        ``sandboxed=False`` marks a bare run (no backend, or the caller's
        ``sandbox=False``); the ledger row then says so, which is the only
        durable trace an unsandboxed command leaves.
        """
        session = _extract_session_id(run_manager)
        record_verification_evidence(command, result, session, sandboxed=sandboxed)
        _record_shell_writes(session)
        return result

    def _session_writable_roots(self, session_id: str | None) -> list[Path]:
        """The sandbox's write surface for this call: the session's project root.

        Same source as :meth:`_resolve_cwd`, so the command's cwd and its
        writable面 are always the same directory — a project bound outside the
        repository is writable (it used to be EROFS), and the repository is NOT
        writable for a session bound elsewhere (it used to be, which made
        ``terminal`` a way around the external-path gate).
        """
        cwd = self._resolve_cwd(session_id)
        roots = [Path(cwd)] if cwd else []
        return with_own_session_root(roots, session_id)

    def _resolve_sandbox_argv(
        self,
        cmd_str: str,
        env: dict[str, str],
        writable_roots: list[Path],
    ) -> tuple[list[str] | None, dict[str, str]]:
        """Resolve the sandboxed argv for ``cmd_str`` (list-exec form).

        Returns ``(None, env)`` when the shell fallback must be used: policy
        OFF (get_backend never consulted) or no usable backend (ONE loguru
        degrade info line — the tool layer owns it, get_backend stays
        silent). REQUIRED + unavailable raises RuntimeError inside
        get_backend, wrapped here into a ToolException so
        handle_tool_error=True surfaces it as a tool error.
        """
        policy = read_policy()
        if policy is SandboxPolicy.OFF:
            return None, env
        try:
            backend = get_backend(policy)
        except RuntimeError as exc:
            raise ToolException(str(exc)) from exc
        if backend is None:
            logger.info(
                "terminal: sandbox unavailable "
                f"(policy={policy.value}) — running unsandboxed "
                "(HITL-gated when an operator is in scope)"
            )
            return None, env
        # List-exec form for the sandbox: the backend owns the shell choice,
        # because Windows' AppContainer cannot host Git Bash (MSYS2 needs
        # global named objects) — it answers cmd.exe while a POSIX host gets
        # /bin/sh. Both are semantically identical to shell=True on that host.
        return backend.wrap(backend.sandbox_shell(cmd_str), env, writable_roots)

    # ── Sync execution paths ────────────────────────────────────────────────

    def _execute_sync(
        self,
        argv: str | list[str],
        *,
        shell: bool,
        env: dict[str, str] | None,
        encoding: str,
        cwd: str | None = None,
        session_id: str = "",
        timeout: int = TERMINAL_TIMEOUT,
        command_text: str = "",
    ) -> str:
        """Single sync spawn point: Popen with explicit encoding + timeout.

        ``shell=True`` only for the string fallback path; the sandboxed path
        execs a list (no shell kwarg at all).
        """
        proc: subprocess.Popen[bytes] | None = None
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
                bash_exe = resolve_windows_bash()
                if bash_exe:
                    proc = subprocess.Popen(
                        [bash_exe, "-c", argv],  # argv is the joined command string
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
            if proc.returncode != 0:
                output = f"Exit code {proc.returncode}\n{output}"
                if _is_network_failure(command_text or argv, proc.returncode):
                    raise ToolException(output)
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
                message += (
                    f"\n\nPartial output before the timeout ({len(partial)} chars):\n\n{partial}"
                )
            return message
        except ToolException:
            # The network-status bridge: let the error surface to
            # ``handle_tool_error`` (ToolMessage(status="error")), not the
            # generic text-returning Exception branch below.
            discard_stdout_tmp(tmp_handle, tmp_path)
            raise
        except Exception as e:
            discard_stdout_tmp(tmp_handle, tmp_path)
            logger.debug("terminal command failed: {!r}", argv[:1], exc_info=True)
            return f"Error: {e}"

    def _run_with_encoding(
        self,
        commands: str | list[str],
        encoding: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        session_id: str = "",
        timeout: int = TERMINAL_TIMEOUT,
    ) -> str:
        """Run command with explicit encoding for stdout/stderr, with timeout.

        The unsandboxed fallback: commands join with ``" && "`` and the spawn
        uses Git Bash (list-exec) when a Windows bash exists, else the platform
        shell via ``shell=True``; ``env=`` and ``cwd=`` ride along unchanged.
        """
        cmd_str = self._join_commands(commands)
        return self._execute_sync(
            cmd_str,
            shell=True,
            env=env,
            encoding=encoding,
            cwd=cwd,
            session_id=session_id,
            timeout=timeout,
            command_text=cmd_str,
        )

    def _run_wrapped(
        self,
        argv: list[str],
        env: dict[str, str],
        cwd: str,
        session_id: str = "",
        timeout: int = TERMINAL_TIMEOUT,
        command_text: str = "",
    ) -> str:
        """Sandboxed sync path: list-exec of the backend-wrapped argv."""
        return self._execute_sync(
            argv,
            shell=False,
            env=env,
            encoding=self._encoding,
            cwd=cwd,
            session_id=session_id,
            timeout=timeout,
            command_text=command_text,
        )

    # ── Tool entry points ───────────────────────────────────────────────────

    @override
    def _run(
        self,
        commands: str | list[str],
        run_manager: CallbackManagerForToolRun | None = None,
        sandbox: bool = True,
        session_id: str = "",
        timeout: int | None = None,
        _proxy_fallback: bool = False,
        **kwargs: Any,
    ) -> str:
        cmd_str = self._join_commands(commands)
        effective_timeout = _resolve_timeout(timeout)
        self._deny_sandbox_bypass(sandbox)
        self._deny_unsandboxed_degrade(sandbox)
        self._check_dangerous(cmd_str)
        self._check_hitl_danger(cmd_str)
        self._check_sensitive_file_access(cmd_str)
        bound_session = resolve_tool_session_id(session_id, run_manager)
        cwd = self._resolve_cwd(bound_session)
        writable_roots = self._session_writable_roots(bound_session)
        # A command can write (`echo > file`, cp, mv) without the file tools;
        # take the turn's shadow snapshot before it runs. Fail-open.
        ensure_checkpoint(bound_session, reason=f"before_write:terminal:{cmd_str[:120]}")

        env = _child_env(bound_session)
        if _proxy_fallback:
            # The first attempt died through the inherited proxy; the retry
            # talks to the network directly (one-shot, this command only).
            env = strip_proxy_env(env)
        if sandbox:
            # The persistent-cwd wrapper needs a POSIX-capable shell; a Windows
            # backend answers cmd.exe, which cannot run it (the shell fallback
            # below re-evaluates with Git Bash instead).
            spawn_str = (
                cmd_str if os.name == "nt" else _wrap_persistent_shell(cmd_str, bound_session)
            )
            argv, wrapped_env = self._resolve_sandbox_argv(spawn_str, env, writable_roots)
            if argv is not None:
                try:
                    return self._record_verification(
                        cmd_str,
                        self._run_wrapped(
                            argv,
                            wrapped_env,
                            cwd,
                            session_id=bound_session,
                            timeout=effective_timeout,
                            command_text=cmd_str,
                        ),
                        run_manager,
                        sandboxed=True,
                    )
                except ToolException as exc:
                    if not _proxy_fallback and _proxy_retry_worthy(cmd_str, env, str(exc)):
                        logger.warning(
                            "terminal: git network command failed through the inherited "
                            "proxy; retrying without proxy variables"
                        )
                        return self._run(
                            commands,
                            run_manager=run_manager,
                            sandbox=sandbox,
                            session_id=session_id,
                            timeout=timeout,
                            _proxy_fallback=True,
                            **kwargs,
                        )
                    raise

        # ShellTool._run delegates to BashProcess which uses subprocess.run(check=True)
        # without timeout — prone to hanging and fails on Windows for console-dependent
        # commands (e.g. `timeout` needs a real console handle). Bypass it entirely and
        # use _run_with_encoding which has proper timeout and encoding handling.
        bash_exe = resolve_windows_bash()
        # A POSIX-capable shell runs the persistent-cwd wrapper: the platform
        # shell on Linux/macOS, Git Bash on Windows. (resolve_windows_bash
        # answers None on POSIX by design — the gate must not depend on it.)
        posix_capable = os.name != "nt" or bool(bash_exe)
        spawn_str = _wrap_persistent_shell(cmd_str, bound_session) if posix_capable else cmd_str
        try:
            return self._record_verification(
                cmd_str,
                self._run_with_encoding(
                    commands if spawn_str == cmd_str else spawn_str,
                    encoding=self._encoding,
                    env=env,
                    cwd=cwd,
                    session_id=bound_session,
                    timeout=effective_timeout,
                ),
                run_manager,
                sandboxed=False,  # no backend (or sandbox=False): a bare run
            )
        except ToolException as exc:
            if not _proxy_fallback and _proxy_retry_worthy(cmd_str, env, str(exc)):
                logger.warning(
                    "terminal: git network command failed through the inherited proxy; "
                    "retrying without proxy variables"
                )
                return self._run(
                    commands,
                    run_manager=run_manager,
                    sandbox=sandbox,
                    session_id=session_id,
                    timeout=timeout,
                    _proxy_fallback=True,
                    **kwargs,
                )
            raise

    async def _run_background(
        self,
        cmd_str: str,
        session_id: str,
        cwd: str | None,
        env: dict[str, str],
        *,
        sandbox: bool,
        writable_roots: list[Path],
    ) -> str:
        """Spawn without waiting: register the task, return its id, notify on exit.

        The child's stdout goes to a RETAINED file (never a temp file, never a
        pipe) so the output can be read while it runs and after it exits; the
        watcher in ``terminal_bg_registry`` owns the exit notification. The
        session's live-task count is capped by ``TERMINAL_BG``.
        """
        import time as _time
        import uuid as _uuid

        from .bg_registry import (
            BackgroundTask,
            background_registry,
            open_background_output,
        )

        if background_registry.running_count(session_id) >= TERMINAL_BG["max_tasks_per_session"]:
            running = [
                task.task_id
                for task in background_registry.list_session(session_id)
                if task.status == "running"
            ]
            return (
                f"Error: this session already has {len(running)} background task(s) running "
                f"(limit {TERMINAL_BG['max_tasks_per_session']}): {', '.join(running)}. "
                "Wait for one to finish (terminal_bg(action='list')) or use the foreground path."
            )

        task_id = f"bg-{_uuid.uuid4().hex[:12]}"
        output_path = open_background_output(session_id, task_id)
        if output_path is None:
            return (
                "Error: could not create the output file for a background task (invalid session)."
            )

        task = BackgroundTask(
            task_id=task_id,
            session_id=session_id,
            pid=None,
            command=cmd_str,
            output_path=output_path,
            started_at=_time.monotonic(),
        )
        handle = output_path.open("ab")
        proc: asyncio.subprocess.Process | None = None
        try:
            # The same shell ladder as the foreground path: sandbox backend,
            # then Git Bash, then the platform shell.
            argv, spawn_env = (
                self._resolve_sandbox_argv(cmd_str, env, writable_roots) if sandbox else (None, env)
            )
            if argv is not None:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdout=handle,
                    stderr=asyncio.subprocess.STDOUT,
                    env=spawn_env,
                    cwd=cwd or str(ROOT_DIR),
                    **_process_group_kwargs(),
                )
            else:
                bash_exe = resolve_windows_bash()
                if bash_exe:
                    proc = await asyncio.create_subprocess_exec(
                        bash_exe,
                        "-c",
                        cmd_str,
                        stdout=handle,
                        stderr=asyncio.subprocess.STDOUT,
                        env=env,
                        cwd=cwd or str(ROOT_DIR),
                        **_process_group_kwargs(),
                    )
                else:
                    proc = await asyncio.create_subprocess_shell(
                        cmd_str,
                        stdout=handle,
                        stderr=asyncio.subprocess.STDOUT,
                        env=env,
                        cwd=cwd or str(ROOT_DIR),
                        **_process_group_kwargs(),
                    )
        except Exception as exc:  # noqa: BLE001 - a refused spawn must not leak the file
            from .bg_registry import discard_background_output

            discard_background_output(task)
            logger.debug("terminal background spawn failed", exc_info=True)
            return f"Error: could not start the background command: {exc}"
        finally:
            handle.close()  # the child holds its own descriptor

        task.pid = proc.pid
        task.pgid = proc.pid  # start_new_session/creationflags made it the leader
        task.live = True
        background_registry.register(task)
        background_registry.start_watcher(task_id, proc, session_id)
        # The panel's "a task exists" edge: an open right-sidebar panel adds the
        # row immediately instead of waiting for the exit. Fail-open inside.
        await background_registry.push_started(task)
        logger.info(
            "terminal: background task {} started (pid {}, session {}): {}",
            task_id,
            proc.pid,
            session_id,
            cmd_str[:120],
        )
        return (
            f"Background task started.\n"
            f"Task ID: {task_id}\n"
            f"PID: {proc.pid}\n"
            f"Output file: {output_path}\n"
            f"You will be notified when it exits. Use terminal_bg(action='list') to check "
            f"status and terminal_bg(action='output', task_id='{task_id}') to read the output."
        )

    async def _adopt_timed_out_background(
        self,
        proc: asyncio.subprocess.Process,
        tmp_path: Path,
        cmd_str: str,
        session_id: str,
        timeout: int,
    ) -> str | None:
        """Turn a timed-out foreground process into a background task (no kill).

        The child keeps its output fd, so its bytes keep landing in the SAME
        tmp file; the task's ``retained_path`` names the ``evicted/`` file the
        watcher moves it to once the child exits (a rename mid-run would fail
        on Windows and would need a cross-device copy on POSIX). ``None`` means
        the adoption could not be registered and the caller must fall back to
        the kill path.
        """
        import time as _time
        import uuid as _uuid

        from .bg_registry import BackgroundTask, background_registry, open_background_output

        task_id = f"bg-{_uuid.uuid4().hex[:12]}"
        retained = open_background_output(session_id, task_id)
        if retained is None:
            return None
        task = BackgroundTask(
            task_id=task_id,
            session_id=session_id,
            pid=proc.pid,
            command=cmd_str,
            output_path=tmp_path,
            started_at=_time.monotonic(),
            pgid=proc.pid,  # start_new_session/creationflags made it the leader
            retained_path=retained,
        )
        task.live = True
        background_registry.register(task)
        background_registry.start_watcher(task_id, proc, session_id)
        await background_registry.push_started(task)
        logger.info(
            "terminal: timed-out foreground command {} adopted as background task {} (pid {})",
            cmd_str[:120],
            task_id,
            proc.pid,
        )
        partial = _read_partial_stdout(tmp_path)
        message = (
            f"Command timed out after {timeout} seconds and was automatically moved to "
            f"the background (task: {task_id}). The process is still running and its "
            f"output keeps being captured. Use terminal_bg(action='output', "
            f"task_id='{task_id}') to check progress, and terminal_bg(action='kill', "
            f"task_id='{task_id}') to stop it. You will be notified when it exits."
        )
        if partial:
            message += f"\n\nPartial output before the timeout ({len(partial)} chars):\n\n{partial}"
        return message

    @override
    async def _arun(
        self,
        commands: str | list[str],
        run_manager: AsyncCallbackManagerForToolRun | None = None,
        sandbox: bool = True,
        session_id: str = "",
        timeout: int | None = None,
        run_in_background: bool = False,
        _proxy_fallback: bool = False,
        **kwargs: Any,
    ) -> str:
        """Async version: non-blocking subprocess via asyncio.

        Unlike the sync _run() which blocks the event loop with
        proc.communicate(timeout=...), this version uses
        asyncio.create_subprocess_shell/exec so the event loop can
        process cancellation signals (answering=False) while
        the command is running.
        """
        cmd_str = self._join_commands(commands)
        effective_timeout = _resolve_timeout(timeout)
        self._deny_sandbox_bypass(sandbox)
        self._deny_unsandboxed_degrade(sandbox)
        self._check_dangerous(cmd_str)
        self._check_hitl_danger(cmd_str)
        self._check_sensitive_file_access(cmd_str)
        bound_session = resolve_tool_session_id(session_id, run_manager)
        cwd = self._resolve_cwd(bound_session)
        writable_roots = self._session_writable_roots(bound_session)
        # Same fail-open snapshot as the sync path.
        ensure_checkpoint(bound_session, reason=f"before_write:terminal:{cmd_str[:120]}")

        env = _child_env(bound_session)
        if _proxy_fallback:
            # One-shot retry after a proxy-shaped failure: talk to the network
            # directly instead of through the inherited loopback proxy.
            env = strip_proxy_env(env)

        if run_in_background:
            return await self._run_background(
                cmd_str,
                bound_session,
                cwd,
                env,
                sandbox=sandbox,
                writable_roots=writable_roots,
            )

        argv: list[str] | None = None
        spawn_env = env
        ran_sandboxed = False
        if sandbox:
            spawn_str = (
                cmd_str if os.name == "nt" else _wrap_persistent_shell(cmd_str, bound_session)
            )
            argv, spawn_env = self._resolve_sandbox_argv(spawn_str, env, writable_roots)
            ran_sandboxed = argv is not None

        proc = None
        tmp_path: Path | None = None
        tmp_handle: Any = None
        try:
            # Same fd-direct-write contract as the sync path: stdout (merged
            # with stderr) lands in a file, so nothing oversized sits on the
            # event loop's heap and no pipe has to be drained to EOF.
            tmp_path, tmp_handle = open_stdout_tmp(bound_session)
            if argv is not None:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdout=tmp_handle,
                    stderr=asyncio.subprocess.STDOUT,
                    env=spawn_env,
                    cwd=cwd,
                    **_process_group_kwargs(),
                )
                ran_sandboxed = True
            else:
                # Same POSIX-shell preference as the sync path (Git Bash on
                # Windows when installed; the platform shell otherwise). Both
                # POSIX-capable branches run the persistent-cwd wrapper.
                bash_exe = resolve_windows_bash()
                posix_capable = os.name != "nt" or bool(bash_exe)
                spawn_str = (
                    _wrap_persistent_shell(cmd_str, bound_session) if posix_capable else cmd_str
                )
                if bash_exe:
                    proc = await asyncio.create_subprocess_exec(
                        bash_exe,
                        "-c",
                        spawn_str,
                        stdout=tmp_handle,
                        stderr=asyncio.subprocess.STDOUT,
                        cwd=cwd or str(ROOT_DIR),
                        env=env,
                        **_process_group_kwargs(),
                    )
                else:
                    proc = await asyncio.create_subprocess_shell(
                        spawn_str,
                        stdout=tmp_handle,
                        stderr=asyncio.subprocess.STDOUT,
                        cwd=cwd or str(ROOT_DIR),
                        env=env,
                        **_process_group_kwargs(),
                    )
            tmp_handle.close()
            tmp_handle = None
            await asyncio.wait_for(proc.wait(), timeout=effective_timeout)
            output = strip_control_sequences(
                read_or_evict_output(
                    tmp_path, bound_session, self._encoding, evict_prefix="terminal-"
                )
            )
            tmp_path = None  # read or evicted: nothing left to clean
            if not output:
                output = EMPTY_TOOL_RESULT
            if proc.returncode != 0:
                output = f"Exit code {proc.returncode}\n{output}"
                if _is_network_failure(cmd_str, proc.returncode):
                    raise ToolException(output)
                return self._record_verification(
                    cmd_str,
                    output,
                    run_manager,
                    sandboxed=ran_sandboxed,
                )
            return self._record_verification(cmd_str, output, run_manager, sandboxed=ran_sandboxed)
        except TimeoutError:
            # Adopt-or-kill: a live process worth keeping (anything but a bare
            # sleep) moves to the background registry and its output keeps
            # streaming into the tmp file; everything else is killed. BOTH
            # paths report the bytes the command already wrote — a timeout
            # used to discard them.
            if proc and _should_auto_background(cmd_str):
                adopted = await self._adopt_timed_out_background(
                    proc, tmp_path, cmd_str, bound_session, effective_timeout
                )
                if adopted is not None:
                    tmp_path = None  # the task now owns the output file
                    return self._record_verification(cmd_str, adopted, run_manager)
            if proc:
                await akill_process_tree(proc)
            partial = _read_partial_stdout(tmp_path)
            _discard_after_kill(tmp_handle, tmp_path)
            logger.warning(
                "terminal command timed out after {}s: {}", effective_timeout, cmd_str[:120]
            )
            message = (
                f"Terminal command timed out after {effective_timeout} seconds. "
                "The command was forcibly terminated. Please try a simpler command."
            )
            if partial:
                message += (
                    f"\n\nPartial output before the timeout ({len(partial)} chars):\n\n{partial}"
                )
            return self._record_verification(cmd_str, message, run_manager)
        except asyncio.CancelledError:
            if proc:
                # Kill the whole foreground process group, not just the shell:
                # a pipeline/subshell would otherwise survive the stop.
                await akill_process_tree(proc, grace=1.0)
            _discard_after_kill(tmp_handle, tmp_path)
            logger.warning("terminal command cancelled: {}", cmd_str[:120])
            return self._record_verification(
                cmd_str, "Terminal command was cancelled (process tree killed).", run_manager
            )
        except ToolException as exc:
            # Preserve the network-status bridge through the tool wrapper, but
            # first give a git network command one proxy-free retry (measured:
            # a host agent's loopback proxy broke GitHub pushes with
            # gnutls_handshake() failures while a direct push worked).
            discard_stdout_tmp(tmp_handle, tmp_path)
            if not _proxy_fallback and _proxy_retry_worthy(cmd_str, env, str(exc)):
                logger.warning(
                    "terminal: git network command failed through the inherited proxy; "
                    "retrying without proxy variables"
                )
                return await self._arun(
                    commands,
                    run_manager=run_manager,
                    sandbox=sandbox,
                    session_id=session_id,
                    timeout=timeout,
                    run_in_background=run_in_background,
                    _proxy_fallback=True,
                    **kwargs,
                )
            raise
        except Exception as e:
            discard_stdout_tmp(tmp_handle, tmp_path)
            logger.debug("terminal: command dispatch failed", exc_info=True)
            return self._record_verification(cmd_str, f"Error: {e}", run_manager)


def build_terminal_tool() -> SafeShellTool:
    tool = SafeShellTool(root_dir=str(ROOT_DIR))
    tool.handle_tool_error = True
    return tool
