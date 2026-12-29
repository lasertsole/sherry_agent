"""Sandbox abstraction layer: policy parsing, backend contract, platform dispatch.

This module is the single sandbox entry point consumed by the terminal and
python_repl tools. It defines:

- ``SandboxPolicy``: the three-state ``SANDBOX_POLICY`` configuration enum.
- ``parse_policy`` / ``read_policy``: strict env parsing (no silent fallback).
- ``SandboxBackend``: the ABC that the platform backends (bwrap on Linux,
  seatbelt on macOS, AppContainer + restricted token + Job Object on Windows)
  must satisfy.
- ``get_backend``: platform dispatch + probe + degrade semantics.

Backends are imported *lazily* inside ``get_backend`` so this module works even
before the backend modules exist (and so a broken/missing backend module is
treated as "sandbox unavailable", never as a crash).

Precedence matrix (``SANDBOX_POLICY`` x tool-call ``sandbox`` flag)
-------------------------------------------------------------------
This is the authoritative behavior table, tested cell-by-cell in

========== ============================== ==============================
policy     sandbox=True                   sandbox=False
========== ============================== ==============================
required   sandboxed via backend;         DENIED outright (no approval
           RuntimeError if the backend    path exists for it)
           is unavailable on this system
auto       sandboxed via backend; if      HITL approval required (the
           unavailable: degrade to        card is raised by the
           unsandboxed + one loguru       humanInTheLoop middleware)
           warning (warning emitted by
           the tool layer)
off        NEVER sandboxed, NEVER         NEVER sandboxed, NEVER
           approved                       approved
========== ============================== ==============================

Notes:
- ``required`` + ``sandbox=True`` + probe failure raises
  ``RuntimeError("Required sandbox unavailable on {system}")`` from
  ``get_backend`` -- the tool layer surfaces it as a tool error.
- The ``auto`` degrade warning (one loguru line) belongs to the tool layer
  (the sandboxed execution tools), which know whether the call wanted sandboxing;
  ``get_backend`` itself stays silent to avoid double warnings.
- Env parsing is strict: unknown ``SANDBOX_POLICY`` values raise ``ValueError``
  listing the legal values (silent fallback to the default is explicitly NOT
  acceptable -- a typoed safety setting must fail loudly).
- ``read_policy`` reads the environment on EVERY call (no import-time caching)
  so runtime changes and test monkeypatching take effect immediately.
"""

from __future__ import annotations


import hashlib
import importlib
import inspect
import json
import os
import platform
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from enum import Enum
from pathlib import Path
from typing import Any

from loguru import logger

from config.path import SESSIONS_DIR, TEMP_DIR, is_safe_session_segment

__all__ = [
    "SandboxPolicy",
    "NetworkPolicy",
    "SandboxBackend",
    "DEFAULT_PROTECTED_SUBPATHS",
    "parse_policy",
    "read_policy",
    "parse_network_policy",
    "read_network_policy",
    "protected_subpaths_for",
    "validate_extra_writable_roots",
    "resolve_sandbox_grants",
    "record_extra_roots_event",
    "args_approval_digest",
    "tool_command_text",
    "record_sandbox_approval",
    "consume_sandbox_approval",
    "wrap_backend",
    "register_sandbox_backend",
    "get_backend",
    "sandbox_degraded",
    "sandbox_effective",
    "with_own_session_root",
]

#: Default read-deny paths, masked by both OS backends: well-known credential
#: stores that no sandboxed command may read. Extend the list with the
#: ``SHERRY_DENY_READ_PATHS`` env var (``os.pathsep``-separated, ``~`` expanded).
DEFAULT_DENY_READ_PATHS: tuple[str, ...] = (
    "~/.ssh",
    "~/.aws",
    "~/.gnupg",
    "~/.config/gh",
    "~/.docker",
)


def _sensitive_read_paths() -> list[Path]:
    """Return the sensitive read-deny paths: defaults + ``SHERRY_DENY_READ_PATHS``.

    ``SHERRY_DENY_READ_PATHS`` extends the defaults with ``os.pathsep``-separated
    entries (``:`` on Linux/macOS, e.g. ``~/.kube:~/.config/gh``); ``~`` is
    expanded, blank entries are skipped, order is preserved and duplicates are
    dropped. Paths are returned unresolved and may not exist — the bwrap backend
    skips missing mount points (nothing to read), while the seatbelt backend
    emits rules for them anyway (denying a missing path is harmless).
    """
    raw = os.getenv("SHERRY_DENY_READ_PATHS", "")
    entries: list[str] = [*DEFAULT_DENY_READ_PATHS, *raw.split(os.pathsep)]
    paths: list[Path] = []
    for entry in entries:
        cleaned = entry.strip()
        if not cleaned:
            continue
        expanded = Path(os.path.expanduser(cleaned))
        if expanded not in paths:
            paths.append(expanded)
    return paths


class SandboxPolicy(Enum):
    """Three-state sandbox configuration (``SANDBOX_POLICY`` env var)."""

    REQUIRED = "required"  # backend unavailable => reject the command
    AUTO = "auto"  # backend unavailable => degrade to unsandboxed (default)
    OFF = "off"  # sandboxing disabled entirely


def parse_policy(raw: str | None) -> SandboxPolicy:
    """Parse a raw ``SANDBOX_POLICY`` value into a :class:`SandboxPolicy`.

    ``None`` maps to the default (:attr:`SandboxPolicy.AUTO`); any other value
    is matched case-insensitively after stripping surrounding whitespace.
    Unknown values raise ``ValueError`` with the three legal values in the
    message -- a mistyped safety setting must fail loudly, never fall back
    silently.
    """
    if raw is None:
        return SandboxPolicy.AUTO
    normalized = raw.strip().lower()
    if normalized == "required":
        return SandboxPolicy.REQUIRED
    if normalized == "auto":
        return SandboxPolicy.AUTO
    if normalized == "off":
        return SandboxPolicy.OFF
    raise ValueError(
        f"Invalid SANDBOX_POLICY value {raw!r}: expected one of 'required', 'auto', 'off'"
    )


def read_policy() -> SandboxPolicy:
    """Read ``SANDBOX_POLICY`` from the environment.

    Reads on EVERY call (canonical ``os.getenv`` pattern, cf. logs/logger.py)
    -- no import-time caching -- so the policy can be switched at runtime and
    monkeypatched in tests.
    """
    return parse_policy(os.getenv("SANDBOX_POLICY", "auto"))


class NetworkPolicy(Enum):
    """Three-state ``SANDBOX_NETWORK`` configuration."""

    INHERIT = "inherit"  # preserve each backend's current default
    DENY = "deny"  # best-effort network isolation
    ALLOW = "allow"  # keep the host network namespace
    ASK = "ask"  # deny by default; a network_access request needs approval


def parse_network_policy(raw: str | None) -> NetworkPolicy:
    """Parse ``SANDBOX_NETWORK`` strictly; ``None`` -> INHERIT."""
    if raw is None:
        return NetworkPolicy.INHERIT
    normalized = raw.strip().lower()
    if normalized == "inherit":
        return NetworkPolicy.INHERIT
    if normalized == "deny":
        return NetworkPolicy.DENY
    if normalized == "allow":
        return NetworkPolicy.ALLOW
    if normalized == "ask":
        return NetworkPolicy.ASK
    raise ValueError(
        f"Invalid SANDBOX_NETWORK value {raw!r}: expected one of 'inherit', 'deny', 'allow', 'ask'"
    )


def read_network_policy() -> NetworkPolicy:
    """Read ``SANDBOX_NETWORK`` on every call (env is the source of truth)."""
    return parse_network_policy(os.getenv("SANDBOX_NETWORK"))


MAX_EXTRA_WRITABLE_ROOTS = 3


def _resolve_existing(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def validate_extra_writable_roots(
    roots: Sequence[str] | None,
    *,
    project_root: Path | None = None,
) -> list[Path]:
    """Validate per-call ``extra_writable_roots`` (fail-closed).

    Rules: at most 3 entries; each an existing absolute directory; reject ``/``,
    the user's home (or any ancestor of it), the sensitive read-deny paths
    (exact/inside/ancestor), and anything inside a protected path / ``.git``.
    Returns resolved, deduplicated paths; raises ``ValueError`` on any violation.
    """
    if roots is None:
        return []
    if not isinstance(roots, (list, tuple)):
        raise ValueError("extra_writable_roots must be a list of absolute directory paths")
    if len(roots) > MAX_EXTRA_WRITABLE_ROOTS:
        raise ValueError(
            f"extra_writable_roots allows at most {MAX_EXTRA_WRITABLE_ROOTS} directories"
        )
    sensitive: list[Path] = []
    for raw_path in _sensitive_read_paths():
        try:
            resolved = Path(os.path.expanduser(str(raw_path))).resolve()
        except (OSError, RuntimeError):
            resolved = Path(os.path.expanduser(str(raw_path))).absolute()
        sensitive.append(resolved)
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        home = Path.home().absolute()
    project = None
    if project_root is not None:
        project = _resolve_existing(Path(project_root))
    out: list[Path] = []
    for raw in roots:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("extra_writable_roots entries must be non-empty absolute paths")
        candidate = Path(raw.strip())
        if not candidate.is_absolute():
            raise ValueError(f"extra_writable_roots entry must be absolute: {raw!r}")
        if not candidate.exists() or not candidate.is_dir():
            raise ValueError(f"extra_writable_roots entry must be an existing directory: {raw!r}")
        resolved = _resolve_existing(candidate)
        if resolved is None:
            raise ValueError(f"extra_writable_roots entry cannot be resolved: {raw!r}")
        if resolved == resolved.anchor or resolved == Path("/"):
            raise ValueError("extra_writable_roots may not grant the filesystem root")
        if resolved == home or resolved in home.parents:
            raise ValueError("extra_writable_roots may not grant the user's home directory")
        for cred in sensitive:
            if resolved == cred or resolved.is_relative_to(cred) or cred.is_relative_to(resolved):
                raise ValueError(
                    f"extra_writable_roots may not overlap the credential/sensitive tree: {raw!r}"
                )
        # A protected subpath (or .git internals) must never become an extra root.
        parts = resolved.parts
        if ".git" in parts:
            raise ValueError(f"extra_writable_roots may not grant .git internals: {raw!r}")
        if project is not None:
            try:
                rel = resolved.relative_to(project).as_posix()
            except ValueError:
                rel = ""
            if rel == ".sherry" or rel.startswith(".sherry/") or rel == ".sherry":
                raise ValueError(
                    f"extra_writable_roots may not grant the protected .sherry tree: {raw!r}"
                )
        for protected in (".git/hooks", ".git/config", ".sherry"):
            if resolved.as_posix().endswith("/" + protected):
                raise ValueError(f"extra_writable_roots may not grant a protected path: {raw!r}")
        if resolved not in out:
            out.append(resolved)
    return out


def tool_command_text(tool_name: str, args: dict[str, Any]) -> str:
    """Normalized command/query text used in approval digests (shared seam)."""
    if tool_name == "terminal":
        raw = args.get("commands", args.get("command", ""))
        if isinstance(raw, list):
            return " && ".join(str(part) for part in raw)
        return str(raw or "")
    if tool_name == "python_repl":
        return str(args.get("query", "") or "")
    return ""


def args_approval_digest(
    tool_name: str,
    command_text: str,
    *,
    extra_writable_roots: Sequence[str] = (),
) -> str:
    """Stable digest for one-shot sandbox approvals (network / extra roots)."""
    roots = [str(r).strip() for r in (extra_writable_roots or ())]
    payload = json.dumps([tool_name, command_text, roots], separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def resolve_sandbox_grants(
    *,
    tool_name: str,
    session_id: str,
    command_text: str,
    scope: str,
    network_access: bool = False,
    extra_writable_roots: Sequence[str] | None = None,
    project_root: Path | None = None,
) -> tuple[list[Path], NetworkPolicy]:
    """Validate per-call grants and consume their one-shot HITL approvals.

    Returns ``(extra_roots, effective_network_policy)``; raises ``ValueError``
    (callers surface it as a tool error) when validation or approval fails.
    """
    policy = read_policy()
    net = read_network_policy()
    roots_raw = [str(r).strip() for r in (extra_writable_roots or ()) if str(r).strip()]
    extra: list[Path] = []
    if roots_raw:
        if scope != "main":
            raise ValueError(
                f"Extra writable roots require main-session human approval; current scope={scope}"
            )
        if policy is SandboxPolicy.OFF:
            raise ValueError("extra_writable_roots is not available when SANDBOX_POLICY=off")
        extra = validate_extra_writable_roots(roots_raw, project_root=project_root)
        digest = args_approval_digest(tool_name, command_text, extra_writable_roots=roots_raw)
        if not consume_sandbox_approval(session_id, "extra_roots", digest):
            raise ValueError(
                "Extra writable roots require main-session human approval "
                "(approve the request first)"
            )
    effective = net
    if network_access:
        if scope != "main":
            raise ValueError(
                "Network access approval requires main-session human approval; "
                f"current scope={scope}"
            )
        if net is NetworkPolicy.DENY:
            raise ValueError("Network access denied by SANDBOX_NETWORK=deny")
        if net is NetworkPolicy.ALLOW or policy is SandboxPolicy.OFF:
            pass
        else:
            digest = args_approval_digest(tool_name, command_text, extra_writable_roots=roots_raw)
            if not consume_sandbox_approval(session_id, "network", digest):
                raise ValueError(
                    "Network access requires main-session human approval "
                    "(approve the request first)"
                )
            effective = NetworkPolicy.ALLOW
    return extra, effective


def record_extra_roots_event(
    session_id: str,
    tool_name: str,
    roots: Sequence[Path],
    command_text: str = "",
) -> None:
    """Fail-open audit event for a granted per-call extra-writable-root request."""
    if not session_id or not roots:
        return
    try:
        from agent.trajectory_events import record_trajectory_event

        record_trajectory_event(
            session_id,
            "sandbox_extra_roots",
            {
                "tool": tool_name,
                "roots": [str(root) for root in roots],
                "command": command_text[:200],
            },
        )
    except Exception:  # noqa: BLE001 - observability must not break the call
        from loguru import logger

        logger.debug("sandbox_extra_roots audit failed (fail-open)", exc_info=True)


def record_sandbox_approval(session_id: str, kind: str, digest: str) -> None:
    """Record a one-shot HITL approval for ``kind`` (network / extra_roots)."""
    if not session_id or not digest:
        return
    from runtime import state_register_mem

    state_register_mem.set_state(session_id, f"sandbox:{kind}:approved:{digest}", True)


def consume_sandbox_approval(session_id: str, kind: str, digest: str) -> bool:
    """Consume one-shot approval; true only once for the exact digest."""
    if not session_id or not digest:
        return False
    from runtime import state_register_mem

    key = f"sandbox:{kind}:approved:{digest}"
    value = state_register_mem.get_state(session_id, key, False)
    if value:
        state_register_mem.delete_state(session_id, key)
        return True
    return False


#: Project-relative paths inside a writable root that stay read-only in the
#: sandbox (privilege-escalation vectors: git hooks/config, Sherry project config).
#: The whole ``.git`` is deliberately NOT protected — git add/commit/checkout
#: need to write index/objects/refs.
DEFAULT_PROTECTED_SUBPATHS: tuple[str, ...] = (".git/hooks", ".git/config", ".sherry")


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def protected_subpaths_for(root: Path, *, strict: bool = False) -> list[Path]:
    """Resolve the read-only subpaths under *root*.

    Defaults are always protected; ``SANDBOX_PROTECTED_SUBPATHS`` adds extra
    project-relative entries (``os.pathsep``-separated). Entries must be
    relative and contain no ``..`` component; an absolute, escaping, or
    traversal env entry raises ``ValueError`` (fail loudly on a bad safety
    setting). Missing paths are skipped unless ``strict=True`` (tests that
    assert the resolved shape without creating files use strict mode).
    """
    try:
        base = Path(root).resolve()
    except (OSError, RuntimeError):
        base = Path(root).absolute()
    env_entries = [
        entry.strip()
        for entry in os.getenv("SANDBOX_PROTECTED_SUBPATHS", "").split(os.pathsep)
        if entry.strip()
    ]
    entries = [*DEFAULT_PROTECTED_SUBPATHS, *env_entries]
    out: list[Path] = []
    for entry in entries:
        candidate_rel = Path(entry)
        is_env = entry in env_entries
        if candidate_rel.is_absolute() or ".." in candidate_rel.parts:
            if is_env:
                raise ValueError(
                    "SANDBOX_PROTECTED_SUBPATHS entries must be relative paths without '..': "
                    f"{entry!r}"
                )
            logger.warning("ignoring unsafe default protected subpath {!r}", entry)
            continue
        candidate = base / candidate_rel
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            resolved = candidate
        if not _is_within(resolved, base):
            if is_env:
                raise ValueError(
                    f"SANDBOX_PROTECTED_SUBPATHS entry escapes the project root: {entry!r}"
                )
            logger.warning("ignoring protected subpath escaping project root: {!r}", entry)
            continue
        if not strict and not resolved.exists():
            continue
        if resolved not in out:
            out.append(resolved)
    return out


def wrap_backend(
    backend: SandboxBackend,
    cmd: list[str],
    env: dict,
    writable_roots: Sequence[Path],
    *,
    read_only_subpaths: Sequence[Path] = (),
    network_policy: NetworkPolicy | None = None,
    allow_network: bool = False,
) -> tuple[list[str], dict]:
    """Call ``backend.wrap`` with the new options when the backend accepts them.

    Keeps older/test backends whose ``wrap`` only accepts the legacy
    ``allow_network`` keyword working unchanged; real backends implement the
    full contract.
    """
    kwargs: dict[str, Any] = {}
    if read_only_subpaths:
        kwargs["read_only_subpaths"] = tuple(read_only_subpaths)
    if network_policy is not None:
        kwargs["network_policy"] = network_policy
    if allow_network:
        kwargs["allow_network"] = True
    if not kwargs:
        return backend.wrap(cmd, env, writable_roots)
    try:
        params = inspect.signature(backend.wrap).parameters
        accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        if not accepts_var_kw:
            kwargs = {k: v for k, v in kwargs.items() if k in params}
    except (TypeError, ValueError):
        kwargs = {}
    return backend.wrap(cmd, env, writable_roots, **kwargs)


class SandboxBackend(ABC):
    """Contract for OS-native sandbox backends (bwrap / seatbelt / Windows)."""

    #: Whether the backend can enforce ``read_only_subpaths``. Landlock
    #: (allowlist) and the Windows backend currently cannot.
    supports_read_only_subpaths: bool = False

    @abstractmethod
    def probe(self) -> bool:
        """Return True if the sandbox tool is present AND actually works.

        Must never raise (backends catch their own probe exceptions and return
        False); backends may cache the probe result for the process lifetime.
        """
        ...

    @abstractmethod
    def wrap(
        self,
        cmd: list[str],
        env: dict,
        writable_roots: Sequence[Path],
        *,
        allow_network: bool = False,
        read_only_subpaths: Sequence[Path] = (),
        network_policy: NetworkPolicy | None = None,
    ) -> tuple[list[str], dict]:
        """Wrap a command argv + environment for sandboxed execution.

        ``writable_roots`` is the only write surface the wrapped command gets:
        the calling session's project directory and (for terminal / python_repl)
        its own private ``SESSIONS_DIR`` tree, plus the process temp dir, which
        backends append themselves because the sandbox needs a writable
        ``/tmp``. The parameter is REQUIRED — a default would silently restore
        the old "whole ROOT_DIR is writable" behaviour at any call site that
        forgot to pass it, which is exactly the write bypass this contract
        exists to close. An empty list is a caller bug and raises ``ValueError``
        (fail-closed).

        ``allow_network`` keeps the host network namespace for callers that
        must reach a parent-owned loopback socket (PTC's RPC bridge). It is
        opt-in and false by default; the write/read sandbox still applies.
        ``network_policy`` (``SANDBOX_NETWORK`` explicit allow/deny) overrides
        the backend default when supplied; ``None``/inherit keeps today's
        behavior. ``read_only_subpaths`` are absolute paths that stay read-only
        even inside a writable root (backends that cannot subtract from an
        allowed root advertise ``supports_read_only_subpaths = False`` and warn).

        Returns the (wrapped argv, scrubbed env) tuple to be exec'd directly
        (list form, no shell).
        """
        ...

    def sandbox_shell(self, cmd: str) -> list[str]:
        """The shell argv a sandboxed terminal command runs through.

        POSIX hosts use ``/bin/sh -c`` (semantically identical to
        ``shell=True``). The Windows backend overrides this: Git Bash cannot
        initialise inside an AppContainer (the MSYS2 runtime needs global
        named objects an AppContainer cannot open), so the AppContainer shell
        is ``cmd.exe``; with AppContainer disabled the override keeps Git Bash.
        """
        return ["/bin/sh", "-c", cmd]


def with_own_session_root(writable_roots: Sequence[Path], session_id: str | None) -> list[Path]:
    """Append this session's private ``SESSIONS_DIR`` tree to the write surface.

    The own session directory holds only the session's private runtime state
    (plans, attachments, uploads, ``evicted/`` previews, scratch files), which
    the file tools may already read/write without HITL. Sandboxed ``terminal`` /
    ``python_repl`` need the same surface so a session can create, modify and
    delete (``rm``) its own files even when its project directory is bound
    elsewhere — without it the sandbox pinned writes to the project root and the
    own tree was read-only.

    Cross-session isolation is preserved: only ``SESSIONS_DIR/<this session>``
    is added, never the shared sessions root. The directory is created on
    demand (bwrap needs a bind source) and unsafe session ids add nothing.
    """
    roots = list(writable_roots)
    if not session_id or not is_safe_session_segment(session_id):
        return roots
    own = Path(SESSIONS_DIR) / session_id
    try:
        own.mkdir(parents=True, exist_ok=True)
    except OSError:
        # A read-only home keeps the historical surface (the command's own
        # access then fails exactly as it did before).
        return roots
    if own.resolve() not in {root.resolve() for root in roots}:
        roots.append(own)
    return roots


def normalize_writable_roots(writable_roots: Sequence[Path]) -> list[Path]:
    """Validate + normalize the write surface for a sandboxed run.

    Fail-closed contract shared by the backends: an empty list is a caller bug
    (``ValueError``), every entry is resolved, duplicates collapse, and
    ``TEMP_DIR`` is always present because the sandbox itself needs a writable
    temp directory.
    """
    roots = [Path(root) for root in writable_roots if str(root).strip()]
    if not roots:
        raise ValueError(
            "wrap() requires at least one writable root: refusing to sandbox "
            "with an empty write surface (fail-closed)"
        )
    resolved: list[Path] = []
    for root in roots:
        try:
            candidate = root.resolve()
        except (OSError, RuntimeError):
            candidate = root
        if candidate not in resolved:
            resolved.append(candidate)
    temp = Path(TEMP_DIR).resolve() if str(TEMP_DIR).strip() else None
    if temp is not None:
        # bwrap needs a bind-mount SOURCE that exists; a fresh checkout / CI
        # runner has no gitignored ``temp/`` yet, which made every sandboxed
        # command fail with "bwrap: Can't find source path .../temp". The
        # contract already promises TEMP_DIR is always writable, so create it
        # here (fail-open: a read-only home keeps the old error path).
        try:
            temp.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if temp not in resolved:
            resolved.append(temp)
    return resolved


#: Factory for one platform's backend. Registered through
#: :func:`register_sandbox_backend`; the built-ins are lazy import wrappers so
#: this module still imports (and answers ``OFF``) on a checkout where the
#: backend modules are missing.
SandboxBackendFactory = Callable[[], SandboxBackend]

_BACKEND_FACTORIES: dict[str, SandboxBackendFactory] = {}


def _lazy_backend(module: str, class_name: str) -> SandboxBackendFactory:
    """Build a factory that imports the backend only when the platform needs it."""

    def factory() -> SandboxBackend:
        backend_module = importlib.import_module(module)
        return getattr(backend_module, class_name)()

    return factory


def register_sandbox_backend(
    system: str, factory: SandboxBackendFactory, *, replace: bool = False
) -> None:
    """Register (or replace) the backend factory for ``platform.system()``.

    A duplicate registration is refused unless ``replace=True``: two modules
    claiming the same platform is a real conflict, not something to resolve by
    import order. Tests replace a platform to inject a fake backend.
    """
    name = str(system).strip()
    if not name:
        raise ValueError("system must be a non-empty platform name")
    if name in _BACKEND_FACTORIES and not replace:
        raise ValueError(
            f"a sandbox backend is already registered for {name!r}; pass replace=True to override"
        )
    _BACKEND_FACTORIES[name] = factory


def _linux_backend_factory() -> SandboxBackend:
    """bwrap when the binary exists, landlock (kernel LSM) when it does not.

    The eval harness's slim containers ship no bwrap and used to fall all the
    way back to unsandboxed; landlock needs only a 5.13+ kernel. The composite
    keeps bwrap first (it can also mask the credential directories an
    allow-list LSM cannot carve out).
    """
    try:
        from agent.tools.pub_base.sandbox_bwrap import BwrapBackend

        backend = BwrapBackend()
        if backend.probe():
            return backend
    except ImportError:
        pass  # a broken bwrap module degrades to the landlock probe
    from agent.tools.pub_base.sandbox_landlock import LandlockBackend

    return LandlockBackend()


register_sandbox_backend("Linux", _linux_backend_factory)
register_sandbox_backend(
    "Darwin", _lazy_backend("agent.tools.pub_base.sandbox_seatbelt", "SeatbeltBackend")
)
register_sandbox_backend(
    "Windows", _lazy_backend("agent.tools.pub_base.sandbox_win", "WinSandboxBackend")
)


def get_backend(policy: SandboxPolicy) -> SandboxBackend | None:
    """Platform dispatch + probe. Return a usable backend, or ``None``.

    Semantics:
    - ``OFF``: skip probe entirely (no import, no subprocess) -> ``None``.
    - The registered factory for ``platform.system()`` builds the backend
      (Linux -> bwrap, Darwin -> seatbelt, Windows -> restricted token + Job
      Object, anything else -> no factory).
    - Backend imports are lazy and failures degrade: a missing/broken backend
      module is treated as "sandbox unavailable".
    - If the backend exists but ``probe()`` fails, or there is no backend for
      this platform:
      - ``REQUIRED``: raise ``RuntimeError("Required sandbox unavailable on "
        "{system}")``.
      - ``AUTO``/``OFF``: return ``None`` (degrade silently; the tool layer
        owns the one-line loguru degrade warning).
    """
    system = platform.system()

    if policy is SandboxPolicy.OFF:
        # OFF must never touch the filesystem/subprocess: skip probe entirely.
        return None

    backend: SandboxBackend | None = None
    factory = _BACKEND_FACTORIES.get(system)
    if factory is not None:
        try:
            backend = factory()
        except ImportError as exc:
            # Lazy import failure degrades to "sandbox unavailable".
            logger.error("sandbox backend '{}' import failed; isolation disabled: {}", system, exc)
            backend = None

    if backend is not None and backend.probe():
        return backend

    if policy is SandboxPolicy.REQUIRED:
        raise RuntimeError(f"Required sandbox unavailable on {system}")
    return None


def sandbox_effective(requested: bool = True) -> bool:
    """Whether OS sandboxing will actually be used for this call.

    Returns ``False`` when the caller did not request sandboxing, the policy is
    ``OFF``, or the policy is ``REQUIRED``/``AUTO`` and no usable backend exists
    on this platform. ``REQUIRED`` + unavailable normally raises from
    :func:`get_backend`; it is caught here because the middleware only asks
    whether isolation will happen, not whether the call should be refused (the
    tool layer still raises the required-policy error).

    The backend's own ``probe()`` is cached per process, so this is cheap on the
    approval path.
    """
    if not requested:
        return False
    policy = read_policy()
    if policy is SandboxPolicy.OFF:
        return False
    try:
        return get_backend(policy) is not None
    except RuntimeError:
        return False


def sandbox_degraded(requested: bool = True) -> bool:
    """Whether a REQUESTED sandbox will silently degrade to unsandboxed.

    This is the approval predicate: only ``AUTO`` + no usable backend
    degrades. It deliberately excludes:

    * ``sandbox=False`` — the explicit bypass has its own approval card;
    * ``SANDBOX_POLICY=off`` — the operator chose no sandboxing (no approval);
    * ``SANDBOX_POLICY=required`` — the tool layer refuses the call outright.
    """
    if not requested:
        return False
    return read_policy() is SandboxPolicy.AUTO and not sandbox_effective(True)
