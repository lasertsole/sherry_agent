"""PathGuard — centralized path-argument screening for every tool call.

Defense-in-depth for the per-tool ``resolve_project_path()`` /
``resolve_external_path()`` pattern: a tool that forgets its own path checks
still cannot be driven to read a traversal or hard-denied path. Registered in
the main agent chain right after ``ToolCallNormalize`` (wrap order:
``IterationBudget`` → ``ToolGuardrails`` → ``PathGuard`` → tool), so a rejection
is a normal error ``ToolMessage`` that ToolGuardrails can evaluate like any
other tool failure.

Screening contract (conservative by design):

- only string values under the argument names ``file_path`` / ``path`` /
  ``directory`` / ``dir`` are considered; URL-shaped values (``scheme://``) are
  skipped so non-path semantics (e.g. a URL passed as ``path``) are never
  misread as filesystem paths;
- ``..`` traversal components (URL-decoded, backslash-normalized — the shared
  ``has_traversal_component`` predicate) are rejected;
- a value that resolves inside the session's project directory is passed through
  untouched (the root is read per call — this middleware is rebuilt every turn,
  but the session can switch directories at a turn boundary);
- a value that resolves outside that root is passed through **unless** it is
  on the hard-deny floor (the YOLO deny list / system credential files). Any
  other external path is left to the tool's own ``resolve_external_path()``
  HITL flow — intercepting it here would approve (or block) it twice, since
  the tool re-runs the same gate during execution;
- missing/unresolvable targets and unknown exception classes fall through to
  the tool, which owns its own error surface.

The middleware never rewrites arguments and never triggers an approval
interrupt itself; the only approval flow remains the one inside the tools.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from loguru import logger
from typing import override

from config.path import ROOT_DIR
from pub.func.path import has_traversal_component


@dataclass(frozen=True, slots=True)
class _Rejection:
    """A screened path argument that must not reach the tool."""

    key: str
    value: str
    reason: str


_PATH_ARG_KEYS = frozenset({"file_path", "path", "directory", "dir"})


# ── Denial accounting (observability only) ──────────────────────────────────
# A blocked call returns a normal error ToolMessage; the agent may loop on it
# for hundreds of turns without the user ever seeing why nothing is produced.
# Record per-session denial counts here and let the turn boundary surface them
# as a transient notice (turn_runner.on_turn_finished drains + clears). Purely
# additive: the decision path is unchanged, and a miss is never fatal.
_PATH_DENIALS: dict[str, dict[str, Any]] = {}  # {session_id: {"count": int, "paths": set[str]}}


def record_denial(session_id: str, value: str) -> None:
    """Fold one PathGuard rejection into the session's counter."""
    if not session_id:
        return
    entry = _PATH_DENIALS.setdefault(session_id, {"count": 0, "paths": set()})
    entry["count"] += 1
    if value:
        entry["paths"].add(value)


def drain_denials(session_id: str) -> dict[str, Any] | None:
    """Take and clear this session's denial tally; None when there were none.

    Draining (not peeking) means the notice fires once per turn, not once per
    turn forever. The counter is process-local like the reminder throttle — a
    restart simply forgets old denials.
    """
    entry = _PATH_DENIALS.pop(session_id, None)
    if not entry or not entry.get("count"):
        return None
    return {"count": int(entry["count"]), "paths": sorted(entry["paths"])}


def clear_denials(session_id: str) -> None:
    """Drop one session's tally without reporting (session cleanup)."""
    _PATH_DENIALS.pop(session_id, None)


#: Arguments that carry a COMMAND STRING (terminal / python_repl). They are not
#: path arguments, so the path gate above never sees them; this separate screen
#: only rejects the hard-deny floor inside them (see ``_screen_command_paths``).
_COMMAND_ARG_KEYS = frozenset({"commands", "command", "query"})

#: System credential files that are never a legitimate project read; a HITL
#: prompt for them is at best noise. Mirrors the terminal sensitive-file set.
_SYSTEM_DENY_PATHS: tuple[str, ...] = (
    "/etc/passwd",
    "/etc/shadow",
    "/etc/sudoers",
    "/etc/ssh/",
    "/proc/self/environ",
    "/proc/self/cmdline",
    "/proc/self/fd/",
)


def _external_target(value: str, root: Path | None = None) -> Path | None:
    """Resolve value as an external-path candidate; None when unresolvable.

    Relative values are joined onto the session root (``root``), which defaults
    to the module's ``ROOT_DIR`` for session-less callers.
    """
    try:
        target = Path(os.path.expanduser(value))
        if not target.is_absolute():
            target = (root if root is not None else ROOT_DIR) / target
        return target.resolve()
    except (OSError, RuntimeError):
        logger.debug("PathGuard: path resolution fell back", exc_info=True)
        return None


def _is_hard_denied(target: Path) -> bool:
    """Hard-deny floor: the YOLO deny list plus the system credential files.

    A trailing separator on a system deny entry matches that directory and every
    descendant; entries without one are exact matches. ``/proc/self`` entries are
    checked both literally and after ``resolve()`` (which rewrites ``self`` to the
    current PID), so callers pass a path before or after resolution are covered.
    """
    for raw in _SYSTEM_DENY_PATHS:
        candidates = [Path(raw).resolve()]
        if raw.startswith("/proc/self/"):
            candidates.append(Path(raw))
        for candidate in candidates:
            if raw.endswith("/"):
                if target.is_relative_to(candidate):
                    return True
            elif target == candidate:
                return True
    from agent.tools.pub_base.path_utils import _is_yolo_denied

    return _is_yolo_denied(target)


def _screen_path_arg(value: str, root: Path | None = None) -> str | None:
    """Return a rejection reason for value, or None to let the call proceed.

    ``root`` is the session's project directory; the pass/deny policy is
    unchanged (in-root passes, outside the root only the hard-deny floor
    rejects — everything else stays with the tools' HITL flow), only the
    boundary moves with the session.
    """
    if has_traversal_component(value):
        return "path traversal components are not allowed"
    from agent.tools.pub_base.path_utils import PathOutOfBoundsError, resolve_workspace_path

    try:
        resolve_workspace_path(value, root)
    except PathOutOfBoundsError:
        target = _external_target(value, root)
        if target is not None and _is_hard_denied(target):
            return "path is on the hard deny list (credentials / system files)"
    except (OSError, RuntimeError):
        logger.debug("PathGuard: path resolution fell back", exc_info=True)
        return None
    return None


#: Path-looking tokens inside a command string: absolute paths, ``~/…`` and
#: relative paths carrying a traversal component. Deliberately shallow — no
#: shell parsing, no quoting rules — because this screen is a mitigation.
_COMMAND_PATH_RE = re.compile(
    r"""(?P<path>~?/[\w.@+\-/]*|\.\.?/[\w.@+\-/]+)""",
)


#: Shell tokens that make the FOLLOWING path a write target. Deliberately a
#: short, unambiguous list — this screen is a mitigation, not a shell parser.
_WRITE_REDIRECTS = (">", ">>")
_WRITE_COMMANDS = ("tee", "truncate", "shred")
#: ``sed -i`` / ``perl -i`` edit in place: the path is the last argument.
_INPLACE_FLAG = re.compile(r"\b(?:sed|perl|gsed)\b[^|;&]*\s-i\b")


def _write_targets(text: str) -> list[str]:
    """Path-looking tokens this command WRITES to (best effort).

    Extracted from ``>`` / ``>>`` redirects and the obvious writers
    (``tee``, ``truncate``, ``shred``, ``sed -i``). Everything else is treated
    as a read for the floor check below.
    """
    targets: list[str] = []
    tokens = text.split()
    for index, token in enumerate(tokens):
        stripped = token.lstrip("0123456789")  # 2>file, 2>>file
        if stripped in _WRITE_REDIRECTS or stripped.rstrip("&") in _WRITE_REDIRECTS:
            for follow in tokens[index + 1 :]:
                if follow and not follow.startswith("&"):
                    targets.append(follow)
                    break
            continue
        if stripped in ("&>", "&>>"):
            if index + 1 < len(tokens):
                targets.append(tokens[index + 1])
            continue
        name = os.path.basename(stripped.rstrip("/")) or stripped
        if name in _WRITE_COMMANDS and index + 1 < len(tokens):
            for follow in tokens[index + 1 :]:
                if not follow.startswith("-"):
                    targets.append(follow)
                    break
    if _INPLACE_FLAG.search(text):
        # `sed -i s/a/b/ file` — the last non-option token is the edited file.
        for token in reversed(tokens):
            if token and not token.startswith("-") and not token.startswith("'") and "." in token:
                targets.append(token)
                break
    return targets


#: Shell separators inside ONE command string. Splitting on them keeps inline
#: program text (``python -c "import json;d=json.load(...)"``) from being glued
#: into a single "path" token — measured 2026-11-30: the quote-stripped inline
#: Python once became ``json;d=json.load(open(/tmp/x))`` and was then classified
#: as one of Sherry's own source files.
_SHELL_SEPARATORS = re.compile(r"[;()&|\s]+")


def _bare_path_tokens(text: str) -> list[str]:
    """Tokens that look like a relative path (contain ``/`` or a dot).

    Flags, URLs and shell punctuation are dropped. Deliberately crude: a token
    that is NOT a path simply resolves somewhere harmless and is allowed, while
    the ones this exists for (``.models``, ``src/data/auth.db``) resolve inside
    sherry's tree and meet the read policy. Tokens are split on SHELL
    separators, not just whitespace, so inline code is never glued onto a path.
    """
    tokens: list[str] = []
    for raw in _SHELL_SEPARATORS.split(text):
        token = raw.strip("\"'`[]{}<>,")
        if not token or token.startswith("-") or "://" in token or "=" in token:
            continue
        if "/" not in token and "." not in token:
            continue
        tokens.append(token)
    return tokens


#: Commands that start a new cwd scope. A pipe (``|``) does NOT change cwd.
_SHELL_SEGMENT_RE = re.compile(r"(?:&&|\|\||;|\n)")
_CD_TARGET_RE = re.compile(r"(?:^|\s)cd\s+(?:--\s+)?([^\s;&|]+)")


def _command_segments(text: str) -> list[str]:
    """Split a command string on cwd-changing shell separators."""
    return [part for part in _SHELL_SEGMENT_RE.split(text) if part.strip()]


def _segment_cd_root(segment: str, current_root: Path | None) -> Path | None:
    """Resolve a literal ``cd <dir>`` in *segment* into the new root.

    Variables/backticks cannot be resolved statically, so they leave the root
    unchanged (fail-open to the previous behavior). The cd target itself is
    not used for self-path screening; only the paths AFTER it are.
    """
    match = _CD_TARGET_RE.search(segment)
    if match is None:
        return current_root
    raw = match.group(1).strip("\"'`")
    if not raw or "$" in raw or "`" in raw:
        return current_root
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = (current_root if current_root is not None else ROOT_DIR) / path
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return current_root


def _protected_write_reason(target: Path, *roots: Path | None) -> str | None:
    """Reject writes into the sandbox's protected subpaths (static fallback)."""
    from agent.tools.pub_base.sandbox import protected_subpaths_for

    checked: set[Path] = set()
    for root in roots:
        if root is None:
            continue
        try:
            base = Path(root).resolve()
        except (OSError, RuntimeError):
            base = Path(root).absolute()
        if base in checked:
            continue
        checked.add(base)
        try:
            protected_paths = protected_subpaths_for(base, strict=True)
        except ValueError:
            continue
        for protected in protected_paths:
            if target == protected or target.is_relative_to(protected):
                try:
                    rel = protected.relative_to(base).as_posix()
                except ValueError:
                    rel = str(protected)
                return f"command writes a protected path ({rel})"
    return None


def _screen_command_paths(
    command: str, root: Path | None = None, session_id: str = ""
) -> str | None:
    """Rejection reason when a command string names a denied path.

    Two hard-deny classes: the system floor (credentials) and SHERRY'S OWN
    non-whitelisted files. Read-looking paths are screened against the READ
    policy, extracted WRITE targets against the (narrower) WRITE policy — that
    is what catches both ``cat .models`` and ``echo x > agent/core.py``.

    A MITIGATION, not a barrier: base64, shell variables and runtime-built
    paths can still hide a path. A literal ``cd <dir>`` IS tracked now (split
    on ``&&`` / ``||`` / ``;`` / newline): relative tokens after it resolve
    against the cd target, so ``cd other_repo && cat x >> app/core.py`` is not
    misread as writing ``sherry_agent/app/core.py`` (2026-12-14).

    The command is scanned first with the raw text and then with the shell
    quoting/escaping characters stripped, so ``cat '/etc/passwd'`` and
    ``cat /etc/pas\\swd`` still hit the floor.
    """
    if not command.strip():
        return None
    from agent.tools.pub_base.self_path_policy import classify_self_path

    candidates = {command}
    stripped = command.replace("\\", "").replace('"', "").replace("'", "")
    candidates.add(stripped)
    for text in candidates:
        current_root = root
        for segment in _command_segments(text):
            current_root = _segment_cd_root(segment, current_root)
            # 1. Write targets, by TOKEN (a bare relative path like ``agent/x.py``
            #    has no leading slash, so the path regex below never sees it).
            for token in _write_targets(segment):
                target = _external_target(token, current_root)
                if target is None:
                    continue
                if _is_hard_denied(target):
                    return (
                        "command writes a path on the hard deny list (credentials / system files)"
                    )
                protected_reason = _protected_write_reason(target, root, current_root)
                if protected_reason is not None:
                    return protected_reason
                reason = classify_self_path(target, session_id, "write")
                if reason is not None:
                    return reason
            # 2. Bare path tokens (``.models``, ``src/data/auth.db``) that carry no
            #    leading slash / dot-slash and therefore miss the regex below.
            #    A relative token needs a real project root: without one the old
            #    fallback resolved it against ROOT_DIR (the packaged app's own
            #    install tree), which turned harmless inline code into "Sherry's own
            #    source" (2026-11-30). Without a root only the hard floor applies.
            for token in _bare_path_tokens(segment):
                target = _external_target(
                    token, current_root if current_root is not None else ROOT_DIR
                )
                if target is None:
                    continue
                if _is_hard_denied(target):
                    return "command names a path on the hard deny list (credentials / system files)"
                if current_root is None:
                    continue
                reason = classify_self_path(target, session_id, "read")
                if reason is not None:
                    return reason
            # 3. Path-looking tokens: the system floor first, then the read policy.
            for match in _COMMAND_PATH_RE.finditer(segment):
                value = match.group("path").rstrip("\"',;|&")
                if not value or "://" in value:
                    continue
                target = _external_target(value, current_root)
                if target is None:
                    continue
                if _is_hard_denied(target):
                    return "command names a path on the hard deny list (credentials / system files)"
                reason = classify_self_path(target, session_id, "read")
                if reason is not None:
                    return reason
    return None


def _session_id(request: ToolCallRequest) -> str:
    """The calling session's id (empty for a state-less caller)."""
    state = getattr(request, "state", None)
    session_id = state.get("session_id") if isinstance(state, dict) else None
    return session_id if isinstance(session_id, str) else ""


def _session_project_root(request: ToolCallRequest) -> Path | None:
    """The session's effective project directory, or None for a state-less caller.

    The session id travels in the graph state (the same ``session_id`` every
    path-aware tool injects). An UNBOUND session still has an effective root —
    ``SHERRY_PROJECT_DIR`` / ``sherry.jsonc project_dir`` — and returning None
    here made relative command write targets resolve against ``ROOT_DIR``
    (Sherry's checkout), so ``> project.godot`` was rejected as writing
    Sherry's own source while the session legitimately worked in
    ``stage_game_arena`` (measured 2026-12-14).
    """
    state = getattr(request, "state", None)
    session_id = state.get("session_id") if isinstance(state, dict) else None
    if not isinstance(session_id, str) or not session_id:
        return None
    from agent.tools.pub_base import session_workspace_root

    bound = session_workspace_root(session_id)
    if bound is not None:
        return bound
    from config.path import resolve_default_project_dir

    return resolve_default_project_dir()


class PathGuard(AgentMiddleware):
    """Reject tool calls whose path arguments are definitively out of bounds."""

    def _find_rejection(self, request: ToolCallRequest) -> _Rejection | None:
        args: Any = request.tool_call.get("args")
        if not isinstance(args, dict):
            return None
        root = self._session_project_root(request)
        session_id = _session_id(request)
        for key in sorted(_PATH_ARG_KEYS):
            value = args.get(key)
            if not isinstance(value, str):
                continue
            candidate = value.strip()
            if not candidate or "://" in candidate:
                continue
            reason = _screen_path_arg(candidate, root)
            if reason is not None:
                return _Rejection(key=key, value=value, reason=reason)
        # Command strings (terminal / python_repl) never carry a path argument,
        # so they get their own hard-deny-only screen.
        for key in sorted(_COMMAND_ARG_KEYS):
            value = args.get(key)
            texts = value if isinstance(value, list) else [value]
            for text in texts:
                if not isinstance(text, str):
                    continue
                reason = _screen_command_paths(text, root, session_id)
                if reason is not None:
                    return _Rejection(key=key, value=text, reason=reason)
        return None

    def _session_project_root(self, request: ToolCallRequest) -> Path | None:
        """Session root for this call (thin indirection so tests can stub it)."""
        return _session_project_root(request)

    @staticmethod
    def _blocked_message(request: ToolCallRequest, rejection: _Rejection) -> ToolMessage:
        tool_name = request.tool_call.get("name", "unknown")
        logger.warning(
            "PathGuard blocked {}.{}={!r}: {}",
            tool_name,
            rejection.key,
            rejection.value,
            rejection.reason,
        )
        return ToolMessage(
            content=(
                f"PathGuard: rejected {tool_name}({rejection.key}={rejection.value!r}): "
                f"{rejection.reason}. Use a path inside the project root; external paths "
                "go through the file tools' human-approval flow."
            ),
            tool_call_id=request.tool_call.get("id", ""),
            name=tool_name,
            status="error",
        )

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        logger.bind(middleware=type(self).__name__).debug("wrap_tool_call hook fired")
        rejection = self._find_rejection(request)
        if rejection is not None:
            record_denial(_session_id(request), rejection.value)
            return self._blocked_message(request, rejection)
        return handler(request)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        logger.bind(middleware=type(self).__name__).debug("awrap_tool_call hook fired")
        rejection = self._find_rejection(request)
        if rejection is not None:
            record_denial(_session_id(request), rejection.value)
            return self._blocked_message(request, rejection)
        return await handler(request)
