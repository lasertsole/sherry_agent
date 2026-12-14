"""Terminal tool with sandbox, blacklist, timeout, and env scrubbing.

Sandbox-hardening additions (see wiki/sandbox/README.md): the schema
(``SafeShellInput``), the dangerous-command regex, the scrubbed child env, the
OS-sandbox wrap and the fd-direct-write stdout contract. The implementation of
those pieces lives in ``_internal/`` (split 2026-12-07); THIS module keeps
``SafeShellTool`` and the small helpers that tests monkeypatch through the
``agent.tools.terminal.core`` path, so every existing patch target still binds.
"""

from __future__ import annotations

import asyncio
import locale
import os
import re
import subprocess
from pathlib import Path
from typing import Any, ClassVar, override

from langchain_core.callbacks import (
    AsyncCallbackManagerForToolRun,
    CallbackManagerForToolRun,
)
from langchain_core.tools import BaseTool, ToolException
from langchain_core.tools.base import ArgsSchema
from loguru import logger

from agent.security.command_interception import CommandContext, Decision, RiskTier, evaluate_command
from agent.security.terminal_output import strip_control_sequences
from agent.tools.pub_base import _extract_session_id, resolve_tool_session_id
from agent.tools.pub_base.env_scrub import scrub_env, strip_proxy_env
from agent.tools.pub_base.evidence_recorder import record_verification_evidence
from agent.tools.pub_base.process_reap import akill_process_tree, kill_process_tree
from agent.tools.pub_base.sandbox import (
    NetworkPolicy,
    SandboxPolicy,
    get_backend,
    protected_subpaths_for,
    read_network_policy,
    read_policy,
    record_extra_roots_event,
    resolve_sandbox_grants,
    with_own_session_root,
    wrap_backend,
)
from agent.tools.pub_base.sandbox_guard import SandboxGuardMixin
from agent.tools.pub_base.schema_utils import class_or_instance_schema
from agent.tools.pub_base.shadow_git import ensure_checkpoint
from agent.tools.pub_base.shell_resolver import resolve_windows_bash
from agent.tools.pub_base.stdout_fd import (
    discard_stdout_tmp,
    open_stdout_tmp,
    read_or_evict_output,
)
from config import ROOT_DIR
from config.features import TERMINAL_BG
from pub.func.transcript_repair import EMPTY_TOOL_RESULT
from ._internal.command_policy import (
    _has_proxy_env as _has_proxy_env,
)
from ._internal.command_policy import (
    _is_git_network_command as _is_git_network_command,
)
from ._internal.command_policy import (
    _is_network_failure as _is_network_failure,
)
from ._internal.command_policy import (
    _proxy_retry_worthy as _proxy_retry_worthy,
)
from ._internal.command_policy import (
    _should_auto_background as _should_auto_background,
)
from ._internal.constants import (
    DANGEROUS_COMMAND_REGEX as DANGEROUS_COMMAND_REGEX,
)
from ._internal.constants import (
    TERMINAL_MAX_TIMEOUT as TERMINAL_MAX_TIMEOUT,
)
from ._internal.constants import (
    TERMINAL_TIMEOUT as TERMINAL_TIMEOUT,
)
from ._internal.constants import (
    _BLOCKED_MESSAGE,
    _HITL_DANGER_MESSAGE,
    _HITL_DANGER_REGEX,
    _SENSITIVE_FILE_MESSAGE,
    _SENSITIVE_FILE_PATTERNS as _SENSITIVE_FILE_PATTERNS,
    _EXTERNAL_WRITE_PATTERNS as _EXTERNAL_WRITE_PATTERNS,
    _EXTERNAL_WRITE_EXCLUDE_PREFIXES as _EXTERNAL_WRITE_EXCLUDE_PREFIXES,
    WRITABLE_DIRS_WRITE_MESSAGE as _WRITABLE_DIRS_MESSAGE,
)
from ._internal.evidence import _record_shell_writes as _record_shell_writes
from ._internal.persistent_cwd import _terminal_state_files as _terminal_state_files
from ._internal.persistent_cwd import _wrap_persistent_shell as _wrap_persistent_shell
from ._internal.schema import SafeShellInput as SafeShellInput
from ._internal.spawn import _discard_after_kill as _discard_after_kill
from ._internal.spawn import _process_group_kwargs as _process_group_kwargs
from ._internal.spawn import _read_partial_stdout as _read_partial_stdout
from ._internal.spawn import _resolve_timeout as _resolve_timeout


def _error_detail(exc: BaseException) -> str:
    """A human-readable error string; never an empty ``Error: ``.

    Some OS-level failures (``OSError()`` with no args, a bare ``RuntimeError``)
    stringify to nothing. The old ``f"Error: {e}"`` then reached the agent as a
    contentless error, which it retried until ToolGuardrails blocked the tool
    (measured 2026-12-14: a subagent could not run even ``echo hello`` and had
    no clue why). Include the exception type so the next failure is diagnosable.
    """
    detail = str(exc).strip()
    return detail or f"{type(exc).__name__} (no message)"


def _with_network_deny_hint(output: str, *, sandboxed: bool) -> str:
    """Append the SANDBOX_NETWORK=deny explanation to a sandboxed network failure."""
    if not sandboxed:
        return output
    try:
        if read_network_policy() is NetworkPolicy.DENY:
            hint = "network disabled by SANDBOX_NETWORK=deny"
            return output if hint in output else f"{output}\n{hint}"
    except Exception:  # noqa: BLE001 - hint is advisory only
        logger.debug("terminal: network policy hint lookup failed", exc_info=True)
    return output


def _child_env(session_id: str) -> dict[str, str]:
    """Scrubbed child environment, tagged with the session id.

    ``SHERRY_SESSION_ID`` is what lets a scripted skill address the
    session-scoped artifact store (``sherry-artifact://<session>/<name>``) and
    any other per-session resource; it is not a secret, so the scrubbed
    environment is the only base. Mirrors the user-hook spawn's contract.

    In a bound-project session the resolved ripgrep binary is also exposed as
    ``rg`` via a session-scoped shim dir prepended to PATH, so the agent can use
    it without installing anything. Fail-open: any error leaves PATH unchanged.
    """
    env = scrub_env()
    if session_id:
        env["SHERRY_SESSION_ID"] = session_id
        env = _inject_project_rg(env, session_id)
    return env


def _has_project_binding(session_id: str) -> bool:
    """Whether the session has an explicit project dir (env/default do not count).

    ``current_project_dir()`` always returns a Path (repo root fallback), so it
    cannot answer this: only a session binding means rg injection/grep blocking
    is in scope. Mirrors ``project_dir_source()``'s ``"session"`` state.
    """
    try:
        from runtime.session.project_dir import project_dir_source

        return project_dir_source(session_id) == "session"
    except Exception:  # noqa: BLE001 - fail-open
        return False


def _inject_project_rg(env: dict[str, str], session_id: str) -> dict[str, str]:
    """Prepend a per-session bin dir containing only an ``rg`` shim to PATH.

    The shim lives under ``SESSIONS_DIR/<session_id>/bin`` so session cleanup
    removes it with the rest of the session tree. Fail-open on any error.
    """
    if not _has_project_binding(session_id):
        return env
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg
        from config.path import SESSIONS_DIR

        rg_binary = resolve_rg()
        if not rg_binary:
            return env

        bin_dir = SESSIONS_DIR / session_id / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)

        if os.name == "nt":
            shim = bin_dir / "rg.bat"
            shim.write_text(f'@"{rg_binary}" %*\n', encoding="ascii")
        else:
            shim = bin_dir / "rg"
            shim.write_text(f'#!/bin/sh\nexec "{rg_binary}" "$@"\n', encoding="utf-8")
            os.chmod(shim, 0o755)

        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    except Exception:  # noqa: BLE001
        logger.debug("terminal: rg PATH injection skipped for {}", session_id, exc_info=True)
    return env


# ── Interception trace (evals runtime_trace) ──────────────────────────────
# Each blocked command writes a fail-open trajectory event plus a counting key
# so evals can report "which guard fired how often" per agent. Observability
# only: a broken recorder must never turn a blocked command into an allowed one.

#: (kind → first matching pattern name) for the literal regex guard groups.
_INTERCEPTION_PATTERNS: dict[str, tuple[tuple[str, re.Pattern], ...]] = {
    "dangerous_command": (
        ("rm_recursive", re.compile(r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-[a-z]*r)", re.I)),
        ("mkfs", re.compile(r"mkfs", re.I)),
        ("shutdown", re.compile(r"shutdown", re.I)),
        ("reboot", re.compile(r"reboot", re.I)),
    ),
    "hitl_danger": (
        ("git_reset_hard", re.compile(r"git\s+reset\s+--hard", re.I)),
        ("git_checkout_dot", re.compile(r"git\s+checkout\s+(HEAD\s+)?(--\s*)?\.", re.I)),
        ("git_restore_dot", re.compile(r"git\s+restore\s+(\--staged\s+)?\.", re.I)),
        ("git_clean_fd", re.compile(r"git\s+clean\s+-[a-z]*fd", re.I)),
    ),
    "sensitive_file": (
        ("etc_passwd", re.compile(r"/etc/(passwd|shadow|sudoers)", re.I)),
        ("dotenv", re.compile(r"\.env\b", re.I)),
        ("ssh_dir", re.compile(r"\.ssh/", re.I)),
        ("aws_dir", re.compile(r"\.aws/", re.I)),
    ),
}


def _match_interception_pattern(kind: str, joined: str) -> str:
    """First pattern name matching *joined* for *kind*, else ``"unknown"``."""
    for name, pattern in _INTERCEPTION_PATTERNS.get(kind, ()):
        if pattern.search(joined):
            return name
    return "unknown"


def _record_interception(session_id: str, kind: str, joined: str) -> None:
    """Fail-open trace of one blocked command (trajectory + counter key)."""
    try:
        pattern = _match_interception_pattern(kind, joined)
        from agent.trajectory_events import record_trajectory_event

        record_trajectory_event(
            session_id,
            "interception",
            {"kind": kind, "matched_pattern": pattern, "command_snippet": joined[:200]},
        )
        if session_id:
            from runtime import state_register_mem

            key = f"_interception_{kind}_{pattern}"
            current = int(state_register_mem.get_state(session_id, key, 0) or 0)
            state_register_mem.set_state(session_id, key, current + 1)
    except Exception:  # noqa: BLE001 - observability must not change the block
        logger.debug("terminal interception trace failed (fail-open)", exc_info=True)


# Match grep as a COMMAND (start of the string or after a pipe/&&/||/;), not as
# part of another command such as `git grep` or `echo grep`. Only standalone
# grep is blocked; `git grep` is an intentional git subcommand and stays usable.
_GREP_COMMAND_PATTERN = re.compile(r"(?:^|\|\s*|&&\s*|\|\|\s*|;\s*)(grep|egrep|fgrep)\b")
_GREP_BLOCKED_MESSAGE = (
    "ripgrep (rg) is available in this project. Use `rg` instead of `grep`.\n"
    "rg is faster, respects .gitignore by default, and shows results in a\n"
    "cleaner format. Examples:\n"
    "  rg 'pattern'                    # search current dir recursively\n"
    "  rg 'pattern' src/ --type py     # search only Python files\n"
    "  rg 'pattern' -i                 # case-insensitive\n"
    "  rg 'pattern' -l                 # list files with matches only\n"
    "  rg 'pattern' -A 5 -B 2          # show context lines"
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

    args_schema: ArgsSchema | None = SafeShellInput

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
    def _default_command_context(session_id: str = "") -> CommandContext:
        """Main-session context for direct static-guard calls."""
        return CommandContext(
            session_id=session_id,
            scope="main",
            platform="windows" if os.name == "nt" else "posix",
            shell="sh",
            approval_mode="smart",
        )

    def _command_context(self, session_id: str) -> CommandContext:
        """Build the engine context for a tool execution.

        Child tools carry ``caller_scope`` / ``sandbox_operator`` metadata from
        the spawn tool policy; a main session may also carry the session YOLO /
        confirm-all flags in the state register.
        """
        meta = self._tool_metadata()
        scope = str(meta.get("caller_scope", "main") or "main")
        inherited_yolo = bool(meta.get("sandbox_operator"))
        approval_mode = "smart"
        if inherited_yolo:
            approval_mode = "off"
        if os.environ.get("SHERRY_YOLO_MODE", "").strip().lower() in ("1", "true", "yes"):
            approval_mode = "off"
        if session_id and not inherited_yolo and approval_mode != "off":
            try:
                from runtime import state_register_mem
                from runtime.session.state_keys import StateKey

                if state_register_mem.get_state(session_id, StateKey.HITL_SESSION_YOLO, False):
                    approval_mode = "off"
                elif state_register_mem.get_state(
                    session_id, StateKey.HITL_SESSION_CONFIRM_ALL, False
                ):
                    approval_mode = "confirm_all"
            except Exception:  # noqa: BLE001 - context lookup is best-effort
                logger.debug("terminal: command context state lookup failed", exc_info=True)
        platform = "windows" if os.name == "nt" else "posix"
        if platform == "windows":
            shell = "git-bash" if resolve_windows_bash() else "cmd"
        else:
            shell = "sh"
        try:
            sandbox_policy = read_policy().value
        except Exception:  # noqa: BLE001
            sandbox_policy = "auto"
        try:
            from agent.tools.pub_base.sandbox import sandbox_effective

            sandbox_available = bool(sandbox_effective(True))
        except Exception:  # noqa: BLE001
            sandbox_available = True
        return CommandContext(
            session_id=session_id,
            scope=scope,
            platform=platform,
            shell=shell,
            approval_mode=approval_mode,
            sandbox_policy=sandbox_policy,
            sandbox_available=sandbox_available,
            inherited_yolo=inherited_yolo,
        )

    @staticmethod
    def _terminal_block_tags() -> frozenset[str]:
        return frozenset({"rm_recursive_force", "rm_recursive", "mkfs", "shutdown_reboot"})

    @staticmethod
    def _hitl_danger_tags() -> frozenset[str]:
        return frozenset(
            {
                "git_reset_hard",
                "git_checkout_discard_all",
                "git_restore_dot",
                "git_clean_fd",
                "git_clean_force",
            }
        )

    @staticmethod
    def _check_dangerous(joined: str, session_id: str = "") -> None:
        """Raise on a hardline or legacy terminal-blocked command (all scopes)."""
        result = evaluate_command(joined, SafeShellTool._default_command_context(session_id))
        tags = {f.tag for f in result.findings}
        if result.risk == RiskTier.HARDLINE or tags & SafeShellTool._terminal_block_tags():
            _record_interception(session_id, "dangerous_command", joined)
            raise ToolException(_BLOCKED_MESSAGE)

    @staticmethod
    def _check_hitl_danger(joined: str, session_id: str = "") -> None:
        """Block commands that discard uncommitted work (git reset --hard etc)."""
        result = evaluate_command(joined, SafeShellTool._default_command_context(session_id))
        tags = {f.tag for f in result.findings}
        if tags & SafeShellTool._hitl_danger_tags() or _HITL_DANGER_REGEX.search(joined):
            _record_interception(session_id, "hitl_danger", joined)
            raise ToolException(_HITL_DANGER_MESSAGE)

    def _check_command_policy(self, cmd_str: str, session_id: str) -> None:
        """Single tool-layer command gate: hardline, legacy blocks, severity."""
        result = evaluate_command(
            cmd_str,
            self._command_context(session_id),
            record_audit=True,
            source="terminal",
        )
        tags = {f.tag for f in result.findings}
        if result.risk == RiskTier.HARDLINE or tags & self._terminal_block_tags():
            _record_interception(session_id, "dangerous_command", cmd_str)
            raise ToolException(_BLOCKED_MESSAGE)
        if tags & self._hitl_danger_tags() or _HITL_DANGER_REGEX.search(cmd_str):
            _record_interception(session_id, "hitl_danger", cmd_str)
            raise ToolException(_HITL_DANGER_MESSAGE)
        if result.decision == Decision.FORBIDDEN:
            _record_interception(session_id, "command_forbidden", cmd_str)
            detail = result.reason or "forbidden in this scope"
            raise ToolException(f"Blocked: {detail}")

    @staticmethod
    def _check_sensitive_file_access(joined: str, session_id: str = "") -> None:
        """Raise when the command string tries to read a sensitive file.

        Runs after :meth:`_check_dangerous` and before any spawn. This is a
        mitigation layer (literal regex), not a read barrier — see the
        ``_SENSITIVE_FILE_PATTERNS`` comment for the known bypasses; the OS
        sandbox read-shield is the actual barrier.
        """
        for pattern in _SENSITIVE_FILE_PATTERNS:
            if pattern.search(joined):
                _record_interception(session_id, "sensitive_file", joined)
                raise ToolException(_SENSITIVE_FILE_MESSAGE)

    @staticmethod
    def _check_grep_blocked(joined: str, session_id: str) -> None:
        """Block standalone grep when rg is available in a bound-project session.

        The block is hard (a ToolException with guidance) so the agent switches
        to rg instead of ignoring an advisory nudge. No-op when the session has
        no project binding, rg is unavailable, or either lookup fails — the
        classic grep fallback must stay usable outside those conditions.
        """
        if not _GREP_COMMAND_PATTERN.search(joined):
            return
        if not _has_project_binding(session_id):
            return
        try:
            from agent.tools.pub_base.rg_resolver import resolve_rg

            if not resolve_rg():
                return
        except Exception:  # noqa: BLE001 - fail-open
            return
        _record_interception(session_id, "grep_blocked", joined)
        raise ToolException(_GREP_BLOCKED_MESSAGE)

    @staticmethod
    def _check_writable_dir_violation(joined: str, session_id: str) -> None:
        """Reject shell writes outside the caller's frozen writable_dirs.

        Covers the common redirect / cp / mv / tee idioms via literal regex —
        a mitigation (not a barrier) that applies even when the OS sandbox is
        OFF. The scope is looked up from the session's run record by the shared
        helper; a main agent / legacy child has no scope and is unaffected.
        """
        from agent.tools.pub_base.path_utils import (
            is_writable_subpath,
            normalize_writable_dir,
            session_writable_dirs,
        )

        writable_dirs = session_writable_dirs(session_id)
        if not writable_dirs:
            return
        try:
            from runtime.session.project_dir import current_project_dir

            project_root = current_project_dir(session_id)
        except Exception:  # noqa: BLE001 - no root means no meaningful scope
            return
        for pattern in _EXTERNAL_WRITE_PATTERNS:
            for match in pattern.finditer(joined):
                target = match.group(match.lastindex or 0)
                if not target or target in {"/dev/null", "/dev/stdout", "/dev/stderr"}:
                    continue
                try:
                    target_path = Path(target).expanduser()
                    # Shell relative paths resolve against the command's cwd,
                    # which is the session project root — not the Sherry
                    # process cwd. Resolve there so in-scope relative writes
                    # are not falsely rejected.
                    resolved = (
                        target_path.resolve()
                        if target_path.is_absolute()
                        else (project_root / target_path).resolve()
                    )
                except (OSError, ValueError):
                    continue
                resolved_str = str(resolved)
                if any(resolved_str.startswith(ex) for ex in _EXTERNAL_WRITE_EXCLUDE_PREFIXES):
                    continue
                if any(
                    is_writable_subpath(resolved, normalize_writable_dir(d, project_root))
                    for d in writable_dirs
                ):
                    continue  # inside an allowed dir
                _record_interception(session_id, "writable_dirs_violation", joined)
                shown = ", ".join(str(d) for d in writable_dirs)
                raise ToolException(
                    f"Command writes to '{target}' which is outside your writable "
                    f"directories ({shown}). {_WRITABLE_DIRS_MESSAGE}"
                )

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
        write surface is always the same directory — a project bound outside the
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
        *,
        network_policy: NetworkPolicy | None = None,
    ) -> tuple[list[str] | None, dict[str, str]]:
        """Resolve the sandboxed argv for ``cmd_str`` (list-exec form).

        Returns ``(None, env)`` when the shell fallback must be used: policy
        OFF (get_backend never consulted) or no usable backend (ONE loguru
        degrade info line — the tool layer owns it, get_backend stays
        silent). REQUIRED + unavailable raises RuntimeError inside
        get_backend, wrapped here into a ToolException so
        handle_tool_error=True surfaces it as a tool error.

        Protected subpaths (``.git/hooks``, ``.git/config``, ``.sherry`` +
        env additions) are resolved for every writable root; ``network_policy``
        overrides ``SANDBOX_NETWORK`` for one approved request.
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
        try:
            read_only: list[Path] = []
            for root in writable_roots or [Path(ROOT_DIR)]:
                for protected in protected_subpaths_for(root):
                    if protected not in read_only:
                        read_only.append(protected)
            policy_now = network_policy if network_policy is not None else read_network_policy()
        except ValueError as exc:
            raise ToolException(str(exc)) from exc
        effective_network = None if policy_now is NetworkPolicy.INHERIT else policy_now
        # List-exec form for the sandbox: the backend owns the shell choice,
        # because Windows' AppContainer cannot host Git Bash (MSYS2 needs
        # global named objects) — it answers cmd.exe while a POSIX host gets
        # /bin/sh. Both are semantically identical to shell=True on that host.
        return wrap_backend(
            backend,
            backend.sandbox_shell(cmd_str),
            env,
            writable_roots,
            read_only_subpaths=read_only,
            network_policy=effective_network,
        )

    def _call_resolve_sandbox_argv(
        self,
        cmd_str: str,
        env: dict[str, str],
        writable_roots: list[Path],
        network_policy: NetworkPolicy | None,
    ) -> tuple[list[str] | None, dict[str, str]]:
        """Call the resolver without the new keyword for legacy monkeypatch stubs."""
        if network_policy is None:
            return self._resolve_sandbox_argv(cmd_str, env, writable_roots)
        return self._resolve_sandbox_argv(
            cmd_str, env, writable_roots, network_policy=network_policy
        )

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
        sandboxed: bool = False,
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
                bash_exe = resolve_windows_bash()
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
                    raise ToolException(_with_network_deny_hint(output, sandboxed=sandboxed))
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
            logger.warning("terminal command failed: {!r}", argv[:1], exc_info=True)
            return f"Error: {_error_detail(e)}"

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
            sandboxed=True,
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
        network_access: bool = False,
        extra_writable_roots: list[str] | None = None,
        _proxy_fallback: bool = False,
        **kwargs: Any,
    ) -> str:
        cmd_str = self._join_commands(commands)
        effective_timeout = _resolve_timeout(timeout)
        self._deny_sandbox_bypass(sandbox)
        self._deny_unsandboxed_degrade(sandbox)
        bound_session = resolve_tool_session_id(session_id, run_manager)
        self._check_command_policy(cmd_str, bound_session)
        self._check_sensitive_file_access(cmd_str, bound_session)
        self._check_grep_blocked(cmd_str, bound_session)
        self._check_writable_dir_violation(cmd_str, bound_session)
        cwd = self._resolve_cwd(bound_session)
        writable_roots = self._session_writable_roots(bound_session)
        try:
            extra_roots, effective_network = resolve_sandbox_grants(
                tool_name="terminal",
                session_id=bound_session,
                command_text=cmd_str,
                scope=str(self._tool_metadata().get("caller_scope", "main") or "main"),
                network_access=network_access,
                extra_writable_roots=extra_writable_roots,
                project_root=Path(cwd),
            )
        except ValueError as exc:
            raise ToolException(str(exc)) from exc
        for extra_root in extra_roots:
            if extra_root not in writable_roots:
                writable_roots.append(extra_root)
        if extra_roots:
            record_extra_roots_event(bound_session, "terminal", extra_roots, cmd_str)
        net_policy_arg = None if effective_network is NetworkPolicy.INHERIT else effective_network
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
            argv, wrapped_env = self._call_resolve_sandbox_argv(
                spawn_str, env, writable_roots, net_policy_arg
            )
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
                            network_access=network_access,
                            extra_writable_roots=extra_writable_roots,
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
        network_policy: NetworkPolicy | None = None,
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
                self._call_resolve_sandbox_argv(cmd_str, env, writable_roots, network_policy)
                if sandbox
                else (None, env)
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
            logger.warning("terminal background spawn failed", exc_info=True)
            return f"Error: could not start the background command: {_error_detail(exc)}"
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
        network_access: bool = False,
        extra_writable_roots: list[str] | None = None,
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
        bound_session = resolve_tool_session_id(session_id, run_manager)
        self._check_command_policy(cmd_str, bound_session)
        self._check_sensitive_file_access(cmd_str, bound_session)
        self._check_grep_blocked(cmd_str, bound_session)
        self._check_writable_dir_violation(cmd_str, bound_session)
        cwd = self._resolve_cwd(bound_session)
        writable_roots = self._session_writable_roots(bound_session)
        try:
            extra_roots, effective_network = resolve_sandbox_grants(
                tool_name="terminal",
                session_id=bound_session,
                command_text=cmd_str,
                scope=str(self._tool_metadata().get("caller_scope", "main") or "main"),
                network_access=network_access,
                extra_writable_roots=extra_writable_roots,
                project_root=Path(cwd),
            )
        except ValueError as exc:
            raise ToolException(str(exc)) from exc
        for extra_root in extra_roots:
            if extra_root not in writable_roots:
                writable_roots.append(extra_root)
        if extra_roots:
            record_extra_roots_event(bound_session, "terminal", extra_roots, cmd_str)
        net_policy_arg = None if effective_network is NetworkPolicy.INHERIT else effective_network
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
                network_policy=net_policy_arg,
            )

        argv: list[str] | None = None
        spawn_env = env
        ran_sandboxed = False
        if sandbox:
            spawn_str = (
                cmd_str if os.name == "nt" else _wrap_persistent_shell(cmd_str, bound_session)
            )
            argv, spawn_env = self._call_resolve_sandbox_argv(
                spawn_str, env, writable_roots, net_policy_arg
            )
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
            returncode = proc.returncode or 0
            if returncode != 0:
                output = f"Exit code {returncode}\n{output}"
                if _is_network_failure(cmd_str, returncode):
                    raise ToolException(_with_network_deny_hint(output, sandboxed=ran_sandboxed))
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
            if proc and tmp_path is not None and _should_auto_background(cmd_str):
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
                    network_access=network_access,
                    extra_writable_roots=extra_writable_roots,
                    _proxy_fallback=True,
                    **kwargs,
                )
            raise
        except Exception as e:
            discard_stdout_tmp(tmp_handle, tmp_path)
            logger.warning("terminal: command dispatch failed", exc_info=True)
            return self._record_verification(cmd_str, f"Error: {_error_detail(e)}", run_manager)


def build_terminal_tool() -> SafeShellTool:
    tool = SafeShellTool(root_dir=str(ROOT_DIR))
    tool.handle_tool_error = True
    return tool
