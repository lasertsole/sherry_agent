"""Shared path resolution utilities for file tools."""

from __future__ import annotations

import contextlib
import errno
import os

from loguru import logger
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from langchain.agents.middleware.human_in_the_loop import HITLRequest
    from agent.tools.pub_base.self_path_policy import SelfPathMode

from config import ROOT_DIR
from config.path import resolve_default_project_dir
from runtime.session.project_dir import current_project_dir
from runtime.session.state_keys import StateKey

#: Actionable refusal shared by write_file / patch_file / terminal when a write
#: escapes the calling subagent's frozen ``writable_dirs`` scope.
WRITABLE_DIRS_HINT = (
    "You can only modify files within these directories. If you need to write "
    "outside this scope, tell the parent agent so it can spawn a separate child "
    "with the needed access."
)


class PathOutOfBoundsError(ValueError):
    """Raised when a resolved path escapes ROOT_DIR.

    File tools must NOT be able to read/write outside the project root;
    otherwise an LLM-triggered model can exfiltrate secrets (e.g. .env),
    overwrite arbitrary files, or read system paths. Absolute paths that
    resolve outside ROOT_DIR are rejected rather than silently allowed.
    """


# ── Path safety gates ───────────────────────────────────────────────

_WIN32_ERROR_CANT_RESOLVE_FILENAME = 1921


def _reject_traversal_input(file_path: str) -> None:
    """Gate 1: string-level rejection of traversal, before any filesystem I/O.

    Rejects ``~``-prefixed input and any ``..`` path *component*. Component
    matching (``Path(...).parts``) is deliberate: a substring test would
    false-positive on legitimate names such as ``foo..bar`` or a CJK filename
    containing ``..``.
    The reference applies its ``~`` test to a slash-prefixed virtual path, so
    that branch is dead code there; here it runs on the raw input instead.
    """
    if file_path.startswith("~") or any(part == ".." for part in Path(file_path).parts):
        raise PathOutOfBoundsError(f"Path traversal not allowed: {file_path}")


def _is_eloop_oserror(exc: BaseException | None) -> bool:
    """Return True when exc is an OS-level symlink-loop (ELOOP) error."""
    return isinstance(exc, OSError) and (
        exc.errno == errno.ELOOP
        or getattr(exc, "winerror", None) == _WIN32_ERROR_CANT_RESOLVE_FILENAME
    )


def _is_symlink_loop_error(exc: Exception) -> bool:
    """Return True when exc (or a chained cause/context) signals a symlink loop."""
    if _is_eloop_oserror(exc):
        return True
    return isinstance(exc, RuntimeError) and any(
        _is_eloop_oserror(chained) for chained in (exc.__cause__, exc.__context__)
    )


def _raise_if_symlink_loop(path: Path) -> None:
    """Gate 3: raise ELOOP when ``path`` is itself a looping symlink.

    ``Path.resolve()`` stops silently at a symlink loop and hands back the
    looping link, which would later fail in confusing ways. ``stat()`` maps
    that condition to ``OSError(ELOOP)``, turning it into an explicit error.
    """
    if not path.is_symlink():
        return
    try:
        path.stat()
    except OSError as exc:
        if _is_eloop_oserror(exc):
            raise


_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
#: O_PATH (Linux) opens a directory without needing READ permission; on macOS
#: there is no O_PATH, so O_RDONLY is the portable fallback.
_O_DIR_OPEN = getattr(os, "O_PATH", os.O_RDONLY) | _O_DIRECTORY


def _can_walk_beneath() -> bool:
    """Whether component-by-component ``openat`` walking is available here."""
    return (
        os.name != "nt"
        and bool(_O_DIRECTORY)
        and hasattr(os, "O_NOFOLLOW")
        and os.open in os.supports_dir_fd
    )


@contextlib.contextmanager
def _open_dir_no_symlinks(directory: Path, *, readable: bool = False):
    """Yield a dir fd for *directory*, opening every component with O_NOFOLLOW.

    ``directory`` must be absolute and ALREADY RESOLVED (the file tools pass
    ``resolve_workspace_path``'s output). Because each component is opened
    relative to its parent fd and refuses symlinks, an intermediate directory
    swapped for a symlink between validation and open fails instead of
    redirecting the operation outside the project root (the residual TOCTOU the
    single final-component ``O_NOFOLLOW`` used to leave open).

    ``readable`` opens the components with ``O_RDONLY`` instead of ``O_PATH``:
    needed by callers that ``scandir`` the fd (the temp-file sweep), at the
    cost of requiring READ permission on the directory.

    Raises ``OSError`` on a symlinked/looping component or a missing directory.
    """
    target = Path(directory)
    parts = target.parts
    if not target.is_absolute() or not parts:
        raise OSError(errno.EINVAL, "a secure directory walk requires an absolute path")
    flags = (os.O_RDONLY if readable else getattr(os, "O_PATH", os.O_RDONLY)) | _O_DIRECTORY
    fd = os.open("/", flags)
    try:
        for part in parts[1:]:
            next_fd = os.open(part, flags | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def _open_no_follow(path: Path, flags: int, mode: int = 0o644) -> int:
    """Open *path* without following ANY symlink in the path.

    On POSIX the parent directory is walked component-by-component
    (:func:`_open_dir_no_symlinks`) and the final component is opened relative
    to that fd with ``O_NOFOLLOW``. This closes both the final-component and
    the intermediate-directory TOCTOU windows: a link swapped in after
    validation raises ``OSError(ELOOP)`` — the same errno as before.

    ``path`` must be the RESOLVED absolute path returned by the path gates;
    callers never pass a path containing symlinks on purpose. Windows (and any
    platform without dir_fd) keeps the historical final-component check only.
    """
    target = Path(path)
    if _can_walk_beneath() and target.is_absolute():
        with _open_dir_no_symlinks(target.parent) as parent_fd:
            return os.open(target.name, flags | os.O_NOFOLLOW, mode, dir_fd=parent_fd)
    if not hasattr(os, "O_NOFOLLOW"):
        if target.is_symlink():
            raise OSError(errno.ELOOP, "Symbolic link not allowed")
    return os.open(target, flags | getattr(os, "O_NOFOLLOW", 0), mode)


def resolve_workspace_path(file_path: str, workspace_root: Path | None = None) -> Path:
    """Resolve file_path against an explicit workspace root; reject escapes.

    The root-parameterised form of :func:`resolve_project_path`: the same three
    gates (traversal rejection → ``resolve()`` → containment → symlink-loop
    detection), with the boundary supplied by the caller — a session's bound
    project directory — instead of the process-wide constant.

    ``workspace_root=None`` means "the process default"
    (:func:`config.path.resolve_default_project_dir`: ``SHERRY_PROJECT_DIR`` →
    the ``sherry.jsonc`` ``project_dir`` key → ``ROOT_DIR``), so a process with
    nothing configured keeps the historical ``ROOT_DIR`` boundary exactly.

    Relative paths are joined onto the root; absolute paths resolving outside
    it raise :class:`PathOutOfBoundsError`. For paths that legitimately need to
    reach outside, use :func:`resolve_external_path` (HITL-gated) instead.
    """
    # Gate 1 first: traversal input must be rejected without touching the
    # filesystem (resolving the root would be an FS access).
    _reject_traversal_input(file_path)
    root = (
        workspace_root if workspace_root is not None else resolve_default_project_dir()
    ).resolve()
    p = Path(os.path.expanduser(file_path))
    if not p.is_absolute():
        p = root / p
    resolved = p.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise PathOutOfBoundsError(
            f"Path resolves outside project root and is not allowed: {resolved} (root={root})"
        )
    _raise_if_symlink_loop(resolved)
    return resolved


def session_workspace_root(session_id: str | None) -> Path | None:
    """The session's bound project directory, or ``None`` (= process default).

    The single accessor every session-aware tool uses to feed
    :func:`resolve_workspace_path`. Read per call from the register's mem tier
    (cheap, no I/O) — never cached, because the tool objects are process-level
    singletons and a session can switch directories at a turn boundary.
    """
    if not session_id:
        return None
    from runtime.session.project_dir import read_project_dir

    return read_project_dir(session_id)


def resolve_project_path(file_path: str) -> Path:
    """Resolve file_path against the project root; reject paths escaping it.

    Thin wrapper over :func:`resolve_workspace_path` pinned to the module's
    ``ROOT_DIR`` (import-time resolved, monkeypatchable in tests), kept as the
    historical name so existing call sites are untouched. Session-aware callers
    pass their bound project directory to :func:`resolve_workspace_path`
    directly instead.
    """
    return resolve_workspace_path(file_path, ROOT_DIR)


def resolve_within(base: Path, file_path: str) -> Path:
    """Resolve ``file_path`` inside ``base``; reject anything escaping it.

    The file-browser gate: the SAME four steps
    :func:`resolve_workspace_path` runs, but with a mandatory explicit base and
    no session/default fallback, so a caller can never accidentally inherit a
    broader root. ``base`` is resolved first; the traversal rejection happens
    before any filesystem access.

    Raises :class:`PathOutOfBoundsError` for traversal, escapes and symlink
    loops. Callers that answer a client MUST NOT echo the exception text
    unchanged — it names both the resolved path and the root; use
    :func:`safe_error_detail` or a fixed message.
    """
    _reject_traversal_input(file_path)
    root = base.resolve()
    p = Path(os.path.expanduser(file_path))
    if not p.is_absolute():
        p = root / p
    resolved = p.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise PathOutOfBoundsError(
            f"Path resolves outside project root and is not allowed: {resolved} (root={root})"
        )
    _raise_if_symlink_loop(resolved)
    return resolved


def resolve_path(file_path: str) -> Path:
    """Deprecated alias for resolve_project_path."""
    import warnings

    warnings.warn(
        "resolve_path is deprecated; use resolve_project_path",
        DeprecationWarning,
        stacklevel=2,
    )
    return resolve_project_path(file_path)


# ── Model-visible path rendering ────────────────────────────────────


def to_virtual_path(real_path: Path, root: Path | None = None) -> str:
    """Convert a real filesystem path to a virtual path anchored at *root*.

    /home/user/project/src/main.py -> /src/main.py

    ``root=None`` means the module's ``ROOT_DIR`` (the historical anchor).
    Session-aware callers pass the session's project directory so a bound
    session's files keep rendering as ``/src/main.py`` instead of degrading to
    bare filenames. Raises ValueError if the path is outside the anchor.
    """
    anchor = (root if root is not None else ROOT_DIR).resolve()
    return "/" + real_path.resolve().relative_to(anchor).as_posix()


def display_path(real_path: Path, root: Path | None = None) -> str:
    """Safely render a path for model-visible output.

    Returns a virtual path in normal cases. If the path cannot be converted
    (outside the anchor, unresolvable symlink), falls back to just the filename
    so no real root ever leaks.
    """
    try:
        return to_virtual_path(real_path, root)
    except (ValueError, OSError, RuntimeError):
        return real_path.name or "/"


def safe_error_detail(exc: Exception) -> str:
    """Extract an agent-safe error detail string.

    ``OSError.__str__`` embeds the real file path, so those surface only
    ``strerror`` ('Permission denied', path-free); ``UnicodeDecodeError``
    exposes ``.reason`` ('invalid start byte'). Every other exception's
    message is deliberately DROPPED — generic exception text can still embed
    the real root path (for example an error raised mid-``Path.rglob``), and
    this module is always "virtual mode": ROOT_DIR must never leak into
    agent-visible output. Only the exception type name survives.

    Mirrors deepagents ``_safe_detail`` under ``virtual_mode=True``
    (`backends/filesystem.py:1201-1214`), which likewise never falls back to
    ``str(exc)``.
    """
    if isinstance(exc, OSError):
        detail = exc.strerror
    else:
        detail = getattr(exc, "reason", None)
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


# ── State keys ──────────────────────────────────────────────────────

_GLOBAL_SESSION = "__global__"
_YOLO_KEY = StateKey.EXTERNAL_PATH_YOLO
_ALLOWLIST_KEY = StateKey.EXTERNAL_PATH_ALLOWLIST


def _extract_session_id(run_manager) -> str:
    """Session id from a tool's run manager (empty when unavailable).

    Thin facade over the shared resolver (``tool_utils.extract_session_id``):
    callers must treat empty as fail-closed (no HITL approval possible).
    """
    from .tool_utils import extract_session_id

    return extract_session_id(run_manager)


def _is_yolo() -> bool:
    """Check persistent YOLO flag from state_register_db."""
    from runtime import state_register_db

    return bool(state_register_db.get_state(_GLOBAL_SESSION, _YOLO_KEY, False))


def _get_yolo_deny_paths() -> list[str]:
    """Return the YOLO deny list: config defaults + user entries from sherry.jsonc.

    Defaults come first, user additions follow; duplicates are dropped so the
    order stays stable and the first occurrence wins.
    """
    from config.features import HITL_DEFAULTS
    from config.sherry_settings import load_sherry_list_setting

    merged: list[str] = []
    for pattern in (
        *HITL_DEFAULTS.get("yolo_deny_paths", []),
        *load_sherry_list_setting("yolo_deny_paths"),
    ):
        if isinstance(pattern, str) and pattern.strip() and pattern not in merged:
            merged.append(pattern)
    return merged


def _is_yolo_denied(resolved: Path) -> bool:
    """Check whether resolved is on the YOLO deny list.

    Always enforced — even when YOLO is active, the allowlist matches, or a
    subagent inherits its parent's authorization. ``~`` is expanded at check
    time; a pattern with a trailing separator matches that directory and every
    descendant, a pattern without one is an exact match.
    """
    resolved_str = str(resolved)
    for pattern in _get_yolo_deny_paths():
        if not isinstance(pattern, str) or not pattern.strip():
            continue
        raw = os.path.expanduser(pattern.strip())
        is_dir = raw.endswith(("/", "\\"))
        try:
            expanded = Path(raw).resolve()
            if is_dir:
                if resolved.is_relative_to(expanded):
                    return True
            elif resolved_str == str(expanded):
                return True
        except (TypeError, ValueError):
            continue
    return False


def _check_allowlist(resolved: Path, session_id: str) -> bool:
    """Check if resolved path is in the session-level allowlist.

    Checks session_id (self), requester_session_key (parent), and global.
    A directory entry (trailing separator) matches the directory and every
    path beneath it; any other entry is an exact path match.
    """
    from runtime import state_register_mem

    resolved_str = str(resolved)
    for sid in _candidate_session_ids(session_id):
        entries = state_register_mem.get_state(sid, _ALLOWLIST_KEY, [])
        if not entries:
            continue
        for entry in entries:
            if resolved_str == entry:
                return True
            if isinstance(entry, str) and entry.endswith(("/", "\\")):
                try:
                    if resolved.is_relative_to(Path(entry)):
                        return True
                except (TypeError, ValueError):
                    continue
    return False


def _candidate_session_ids(session_id: str) -> list[str]:
    """Return [session_id, requester_session_key, _GLOBAL_SESSION].

    The requester_session_key is looked up from state_register_mem under
    the child's own session_id. Subagents inherit the parent's allowlist.
    """
    from runtime import state_register_mem

    ids = [session_id, _GLOBAL_SESSION]
    requester = state_register_mem.get_state(session_id, StateKey.REQUESTER_SESSION_KEY, "")
    if requester and requester not in ids:
        ids.insert(1, requester)
    return ids


def _add_to_allowlist(resolved: Path, session_id: str, *, mode: str = "file") -> None:
    """Add a resolved path to the session allowlist.

    ``mode="file"`` stores the exact path; ``mode="dir"`` stores a normalized
    directory entry (trailing separator) matching the directory and every
    descendant. Re-adding an existing entry is a no-op.
    """
    from runtime import state_register_mem

    entries = state_register_mem.get_state(session_id, _ALLOWLIST_KEY, [])
    path_str = str(resolved).rstrip("/\\") + "/" if mode == "dir" else str(resolved)
    if path_str not in entries:
        entries.append(path_str)
        state_register_mem.set_state(session_id, _ALLOWLIST_KEY, entries)


def _is_subagent(session_id: str) -> bool:
    """Check if the current session is a subagent by looking up caller_scope."""
    from runtime import state_register_mem

    if not session_id:
        return False
    scope = state_register_mem.get_state(session_id, StateKey.CALLER_SCOPE, "main")
    return scope == "subagent"


def _is_materialized_link_path(path: Path, project_root: Path) -> bool:
    """True when *path* sits under the project root through a materialized link.

    The check is textual (normalized, symlinks NOT followed): the path must be
    below the session's project root, and its first components must match an
    entry the isolated run's manifest materialized. A link the run did not
    record — or a path that merely resolves outside the root — is external.
    """
    try:
        rel = Path(os.path.normpath(path.absolute())).relative_to(project_root)
    except ValueError:
        return False
    if not rel.parts:
        return False

    # Lazy import: the isolation package is a sibling of this one, and only an
    # isolated run ever reaches this branch.
    from agent.tools.subagent.isolation import materialized_paths

    for entry in materialized_paths(project_root):
        try:
            if Path(os.path.normpath(path.absolute())).is_relative_to(project_root / entry):
                return True
        except (OSError, ValueError):
            continue
    return False


def _rewrite_leading_slash_path(file_path: str, root: Path) -> str:
    """Rewrite a failed root-style absolute path (``/django/...``) to the project.

    Models sometimes prefix a repository-relative path with ``/``. The original
    path does not exist, while its first segment exists under the project root —
    only then is it rewritten, so a real absolute path (``/etc/passwd``) is never
    hijacked. The rewrite stays inside the root, so it cannot widen the
    ``PathGuard`` boundary.
    """
    if not file_path.startswith("/") or file_path.startswith("//"):
        return file_path
    try:
        if Path(file_path).exists():
            return file_path
    except OSError:
        return file_path
    relative = file_path.lstrip("/")
    if not relative:
        return file_path
    first = relative.split("/", 1)[0]
    try:
        if not (root / first).exists():
            return file_path
    except OSError:
        return file_path
    candidate = root / relative
    try:
        if candidate.exists() or candidate.parent.exists():
            logger.info(
                "path hint: '{}' does not exist; using project path '{}'",
                file_path,
                candidate,
            )
            return str(candidate)
    except OSError:
        pass
    return file_path


def resolve_tool_path(
    file_path: str,
    session_id: str,
    action_desc: str,
    *,
    mode: str = "read",
) -> tuple[Path, Path | None, str | None]:
    """Resolve a tool's file argument: ``(root, resolved, error_json)``.

    The in-root gate runs first (PathGuard has already run — this is the second
    line of defense); a path that escapes it may still be approved through the
    external-path HITL flow, and a refusal comes back as the error JSON callers
    return verbatim. ``action_desc`` words the approval prompt ("read file",
    "write file", …), and ``mode`` selects the sherry-self allow-list: the
    in-root pass is NOT the end of the story, because with nothing configured
    the in-root root is the checkout itself — so every in-root success is also
    checked against the self-path policy (``read`` / ``write``).
    """
    from agent.tools.pub_base.tool_utils import tool_error

    root = current_project_dir(session_id)
    file_path = _rewrite_leading_slash_path(file_path, root)
    try:
        resolved = resolve_workspace_path(file_path, root)
    except PathOutOfBoundsError:
        try:
            resolved = resolve_external_path(
                file_path, session_id=session_id, action_desc=action_desc, mode=mode
            )
        except PathOutOfBoundsError as e:
            return root, None, tool_error(str(e))
        return root, resolved, None
    # In-root success: still sherry's own file when the session root IS the
    # checkout (the default). The external branch above enforces the same policy
    # for absolute paths that point into the self tree from another root.
    try:
        enforce_self_path_policy(resolved, session_id, action_desc, mode)
    except PathOutOfBoundsError as e:
        return root, None, tool_error(str(e))
    return root, resolved, None


def _absolute_candidate(file_path: str) -> Path:
    """The raw path as an absolute Path (``~`` expanded, relative → ROOT_DIR)."""
    p = Path(os.path.expanduser(file_path))
    if not p.is_absolute():
        p = ROOT_DIR / p
    return p


def _inside_session_root(resolved: Path, project_root: Path, candidate: Path) -> bool:
    """True when the path is not external by the session-scoped routes.

    1b. inside the session's OWN project directory — the operator pointed the
        agent at that directory, so neither it nor anything beneath it is an
        "external file". Checked here as well as in the tools' first resolution
        (``resolve_workspace_path``) because a caller can arrive with the
        process default as its root (cold mem tier, e.g. right after a restart);
        the selected directory must never prompt whichever route a tool takes;
    1c. inside the project dir but reached THROUGH a materialized isolation
        link: a worktree cannot carry ignored paths, so the run's manifest
        records the ones its tree links to (``src/``, the session workspace, …).
        Following such a link stays inside the isolation, so it is not an
        "external file" read; only a RECORDED materialization qualifies, so an
        arbitrary symlink out of the tree still prompts.

    The repository fast path (1a) is checked by the caller BEFORE this runs: it
    needs no state lookup, and an internal path must never consult the register.
    """
    if resolved == project_root or resolved.is_relative_to(project_root):
        return True
    return _is_materialized_link_path(candidate, project_root)


def _self_access_prompt(
    resolved: Path, project_root: Path, action_desc: str, mode: str
) -> HITLRequest:
    """The approval card for a path over sherry's own files.

    Deliberately narrower than the external card: ``approve`` or ``reject`` only.
    YOLO ("allow all external paths forever") and the session allowlist are
    convenience channels for the USER's files; neither may permanently unlock
    sherry's own source, credentials or runtime state, so the approval is always
    one-shot.
    """
    from langchain.agents.middleware.human_in_the_loop import (
        ActionRequest,
        HITLRequest,
        ReviewConfig,
    )

    what = "MODIFY" if mode == "write" else "READ"
    action_request = ActionRequest(
        name="sherry_self_access",
        args={"path": str(resolved), "mode": mode},
        description=(
            f"Sherry self-file access approval — this {what}s sherry's OWN files\n"
            f"  Path: {resolved}\n"
            f"  Project root: {project_root}\n"
            f"  Intent: {action_desc or 'unspecified'}\n\n"
            + (
                "  A write here changes sherry's source, configuration or runtime state:\n"
                "  it can break the running backend, corrupt another session, or persist a\n"
                "  change across restarts.\n"
                if mode == "write"
                else "  A read here exposes credentials, private memory or another session's\n"
                "  transcript to the model and to the persisted tool result.\n"
            )
            + "\nOptions:\n"
            "  approve — allow this ONE access\n"
            "  reject  — deny\n"
            "(No allow-all: sherry's own files never become permanently unlocked.)"
        ),
    )
    review_config = ReviewConfig(
        action_name="sherry_self_access",
        allowed_decisions=["approve", "reject"],
    )
    return HITLRequest(
        action_requests=[action_request],
        review_configs=[review_config],
    )


def _session_is_subagent(session_id: str) -> bool:
    """Whether this session is a spawned child (so cross-session access is fatal)."""
    session = (session_id or "").strip()
    if not session:
        return False
    try:
        from agent.tools.subagent.registry import get_run_by_child_session_key

        return get_run_by_child_session_key(session) is not None
    except Exception:  # noqa: BLE001 — a probe failure must never block a main agent
        logger.debug("self-path: subagent probe failed", exc_info=True)
        return ":subagent:" in session


def enforce_self_path_policy(
    resolved: Path, session_id: str, action_desc: str, mode: str = "read"
) -> None:
    """Gate one access over sherry's own files (raises when refused).

    MAIN agent: one-shot HITL approval. A SUBAGENT: refused outright — a child
    reading the parent's config or another session's state is cross-session
    leakage with no human in that loop, and the isolation rule is absolute
    (approval there would also hand the child a way to unlock its parent's
    files for the whole tree).
    """
    from agent.tools.pub_base.self_path_policy import classify_self_path

    reason = classify_self_path(resolved, session_id, cast("SelfPathMode", mode))
    if reason is None:
        return

    if _session_is_subagent(session_id):
        raise PathOutOfBoundsError(
            f"{reason}. A subagent may not access the parent session's or another "
            "session's sherry files; ask the parent agent to do it."
        )

    # A headless turn (cron / auto-turn / carrier) has nobody to ask: suspending
    # would strand the graph, and silently allowing would break the one rule
    # that must fail closed. Refuse.
    from agent.middlewares.humanInTheLoop.approval_scope import no_operator_in_scope

    if no_operator_in_scope():
        raise PathOutOfBoundsError(
            f"Sherry self-file access needs operator approval, and this is an "
            f"automated turn with nobody present: {resolved} ({reason})"
        )

    from langgraph.types import interrupt

    prompt = _self_access_prompt(resolved, current_project_dir(session_id), action_desc, mode)
    try:
        hitl_response = interrupt(prompt)
    except RuntimeError as exc:
        # No runnable graph context (a direct tool call from a script or an
        # eval harness): there is no operator to ask, so the access is REFUSED
        # rather than silently allowed — sherry's own files are the one place
        # where "cannot ask" must fail closed.
        raise PathOutOfBoundsError(
            f"Sherry self-file access needs operator approval, which is unavailable "
            f"outside an agent run: {resolved} ({reason}) [{exc}]"
        ) from exc
    decisions = hitl_response.get("decisions", [])
    if not decisions or decisions[0].get("type") != "approve":
        raise PathOutOfBoundsError(f"Sherry self-file access denied: {resolved} ({reason})")


def _external_access_prompt(resolved: Path, project_root: Path, action_desc: str) -> HITLRequest:
    """The approval card for one external path (options + review config)."""
    from langchain.agents.middleware.human_in_the_loop import (
        ActionRequest,
        DecisionType,
        HITLRequest,
        ReviewConfig,
    )

    action_request = ActionRequest(
        name="external_file_access",
        args={"path": str(resolved)},
        description=(
            f"External file access approval\n"
            f"  Path: {resolved}\n"
            f"  Project root: {project_root}\n"
            f"  Intent: {action_desc or 'unspecified'}\n\n"
            f"Options:\n"
            f"  approve      — allow this file only (session-scoped, inherited by subagents)\n"
            f"  approve_dir  — allow entire directory {resolved.parent}/ (session-scoped, "
            f"inherited by subagents)\n"
            f"  yolo         — permanently allow all external paths (no more prompts)\n"
            f"  reject       — deny"
        ),
    )
    review_config = ReviewConfig(
        action_name="external_file_access",
        # ``approve_dir`` / ``yolo`` are this app's own decision ids: the HITL
        # interrupt forwards any id outside langchain's DecisionType literal to
        # the approval handler unchanged.
        allowed_decisions=cast("list[DecisionType]", ["approve", "approve_dir", "yolo", "reject"]),
    )
    return HITLRequest(
        action_requests=[action_request],
        review_configs=[review_config],
    )


def _apply_external_decision(resolved: Path, session_id: str, decision: dict[str, Any]) -> Path:
    """Turn one approval decision into the resolved path (reject raises)."""
    decision_type = decision.get("type", "")

    if decision_type == "approve":
        # Session-scoped: add exact path to allowlist
        _add_to_allowlist(resolved, session_id, mode="file")
        return resolved

    if decision_type == "approve_dir":
        # Session-scoped: add the parent directory (prefix match covers children)
        _add_to_allowlist(resolved.parent, session_id, mode="dir")
        return resolved

    if decision_type == "yolo":
        # Persistent global allow-all
        from runtime import state_register_db

        state_register_db.set_state(_GLOBAL_SESSION, _YOLO_KEY, True)
        return resolved

    # Reject
    msg = decision.get("message", "Rejected by user")
    raise PathOutOfBoundsError(f"External file access denied: {resolved} ({msg})")


def _external_access_hitl(
    resolved: Path, project_root: Path, session_id: str, action_desc: str
) -> Path:
    """Ask the operator about one external path and apply the decision."""
    # Forks and other unattended runs set an explicit empty operator scope:
    # nobody can answer the card, so refuse instead of suspending forever.
    from agent.middlewares.humanInTheLoop.approval_scope import no_operator_in_scope

    if no_operator_in_scope():
        raise PathOutOfBoundsError(
            f"External path access needs operator approval, and this is an "
            f"unattended run with nobody present: {resolved}"
        )

    from langgraph.types import interrupt

    hitl_response = interrupt(_external_access_prompt(resolved, project_root, action_desc))

    decisions: list[dict[str, Any]] = hitl_response.get("decisions", [])
    if not decisions:
        raise PathOutOfBoundsError(f"External access denied (no decision): {resolved}")
    return _apply_external_decision(resolved, session_id, decisions[0])


def resolve_external_path(
    file_path: str,
    *,
    session_id: str,
    action_desc: str = "",
    mode: str = "read",
) -> Path:
    """Resolve a path that may be outside ROOT_DIR, gated by HITL approval.

    Checks (in order):
    1. Inside ROOT_DIR **or inside the session's own project directory** →
       return directly (safe path: the operator pointed the agent at that
       directory, so neither it nor anything beneath it is "external")
    2. YOLO deny list → deny (security floor: checked before YOLO and allowlist)
    2b. Inside THIS session's own ``SESSIONS_DIR/<session_id>`` tree → return
        (main AND child: the private session state the file tools already
        allow; another session's directory is NOT covered)
    3. YOLO flag (state_register_db) → return
    4. Session allowlist (exact or directory-prefix match) → return
    5. Subagent without prior auth → deny (cannot self-approve)
    6. Main agent → HITL interrupt (approve / approve_dir / yolo / reject)

    Args:
        file_path: The path to resolve (relative, absolute, or ~).
        session_id: Current session ID (main or child).
        action_desc: Optional description for the approval prompt.
        mode: ``read`` or ``write`` — selects the sherry-self allow-list; an
            access outside it asks the operator (a subagent is refused).

    Raises:
        PathOutOfBoundsError: If denied by the deny list, by user, or for a
            subagent without prior authorization.
    """
    candidate = _absolute_candidate(file_path)
    resolved = candidate.resolve()

    # 1a. Inside the repository — no state lookup (fast path), but still subject
    # to the sherry-self policy: "inside the checkout" is exactly where the
    # source tree, credentials and runtime state live.
    if resolved == ROOT_DIR or resolved.is_relative_to(ROOT_DIR):
        enforce_self_path_policy(resolved, session_id, action_desc, mode)
        return resolved

    # 1b/1c. Inside the session's project directory (directly or through a
    # recorded materialized link) — the operator pointed the agent there.
    project_root = current_project_dir(session_id).resolve()
    if _inside_session_root(resolved, project_root, candidate):
        enforce_self_path_policy(resolved, session_id, action_desc, mode)
        return resolved

    # 2. YOLO deny list — always enforced, even when YOLO/allowlist would allow
    if _is_yolo_denied(resolved):
        raise PathOutOfBoundsError(
            f"Path is in the YOLO deny list and cannot be accessed: {resolved}"
        )

    # 2b. The CURRENT session's private directory (SESSIONS_DIR/<sid>) is the
    # agent's own working state, not an external path. Both the main agent and
    # its subagents may read/write it without HITL; cross-session paths are NOT
    # covered and still fall through to the checks below.
    from agent.tools.pub_base.self_path_policy import is_own_session_path

    if is_own_session_path(resolved, session_id):
        return resolved

    # 3. YOLO — persistent global allow-all
    if _is_yolo():
        return resolved

    # 4. Session allowlist — exact or directory-prefix match, inherited by subagents
    if _check_allowlist(resolved, session_id):
        return resolved

    # 5. Subagent without prior authorization — cannot self-approve
    if _is_subagent(session_id):
        raise PathOutOfBoundsError(
            f"External path not authorized for subagent: {resolved}. "
            f"Approve this path from the main session first."
        )

    # 6. Main session — trigger HITL interrupt
    return _external_access_hitl(resolved, project_root, session_id, action_desc)


# ── Subagent writable_dirs scope ────────────────────────────────────
#
# A subagent's spawn request freezes a list of writable directories onto its
# run record. Every write path resolves the caller's session to that record and
# checks the target before touching the filesystem. These helpers are shared by
# validation.py (subset admission), write_file / patch_file and terminal. The
# tools never accept a writable_dirs argument from the model: the scope comes
# only from the run record, so a child cannot widen its own boundary by passing
# an empty list.


def normalize_writable_dir(d: str, project_root: Path) -> Path:
    """Resolve a writable_dirs entry to a normalized absolute path."""
    p = Path(d).expanduser()
    if p.is_absolute():
        return p.resolve()
    return (project_root / p).resolve()


def is_writable_subpath(child: Path, parent: Path) -> bool:
    """True when *child* is inside *parent* (or equal), both already resolved."""
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def session_writable_dirs(session_id: str | None) -> list[str]:
    """The frozen writable_dirs for a session, or ``[]`` when unrestricted.

    Main-agent sessions have no run record → no application-level write scope
    (existing path HITL still applies). Lookup is fail-open: a broken/absent
    registry must never block a tool from working.
    """
    if not session_id:
        return []
    try:
        from agent.tools.subagent.registry import get_run_by_child_session_key

        run = get_run_by_child_session_key(session_id)
        if run is None:
            return []
        dirs = getattr(run, "writable_dirs", None) or []
        return list(dirs)
    except Exception:  # noqa: BLE001 - fail-open
        return []


def check_writable_dir(
    resolved: Path,
    session_id: str | None,
    action_desc: str = "write file",
) -> None:
    """Reject a resolved write target outside the caller's writable_dirs.

    Raises :class:`ToolException` with an actionable message so the calling
    agent can adjust (ask the parent to spawn a child with the needed scope).
    Empty scope (main agent / legacy child) is unrestricted for backward
    compatibility. This is the application-level complement to the OS sandbox:
    it also applies when the sandbox is off.
    """
    from langchain_core.tools import ToolException

    writable_dirs = session_writable_dirs(session_id)
    if not writable_dirs:
        return
    try:
        project_root = current_project_dir(session_id)
    except Exception:  # noqa: BLE001 - no root means no meaningful scope check
        return
    resolved = resolved.resolve()
    for entry in writable_dirs:
        if is_writable_subpath(resolved, normalize_writable_dir(entry, project_root)):
            return
    shown = ", ".join(str(d) for d in writable_dirs)
    raise ToolException(
        f"Write rejected: '{resolved}' is outside your writable directories ({shown}). "
        f"{WRITABLE_DIRS_HINT}"
    )


def add_writable_dirs_allowlist(dirs: list[str], session_id: str) -> None:
    """Record operator-approved external writable_dirs in the session allowlist.

    Called after HITL approval at the first spawn layer so the child inherits
    the approval through the existing ``resolve_external_path`` gate
    (``_check_allowlist`` consults the requester session too). Directory mode
    covers the directory and every descendant. Fail-open: a state failure must
    never block the spawn after the operator already said yes.
    """
    if not dirs or not session_id:
        return
    try:
        for entry in dirs:
            resolved = Path(entry).expanduser()
            if not resolved.is_absolute():
                continue
            _add_to_allowlist(resolved.resolve(), session_id, mode="dir")
    except Exception:  # noqa: BLE001 - approval already granted; never re-block
        logger.warning("failed to record writable_dirs allowlist for {}", session_id, exc_info=True)
