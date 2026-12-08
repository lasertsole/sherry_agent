"""Capability model for WASM plugins (deny by default, glob-allow explicitly).

Two enforcement layers, matching ADR-0006:

1. **WASI preopen** — a directory-level barrier. Only directories derived from
   declared ``fs_read``/``fs_write`` patterns are preopened, and read-only
   patterns are preopened with ``fs_mutable=False``.
2. **Host-function glob check** — every ``host_read_file``/``host_write_file``
   call is checked against the manifest's glob patterns. A violation raises
   ``CapabilityDenied``; the host converts it into a WASM trap so the plugin
   dies immediately instead of silently reading outside its grant.

URL prefixes and environment names are checked the same way: no declaration
means no host function is injected at all ( defence in depth).
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Mapping

from agent.tools.pub_base.path_utils import PathOutOfBoundsError


class CapabilityDeniedError(ValueError):
    """A plugin tried to use a capability/path outside its manifest grant."""


@dataclass(frozen=True)
class Capabilities:
    """Normalised, immutable capability grant from a plugin manifest."""

    fs_read: tuple[str, ...] = ()
    fs_write: tuple[str, ...] = ()
    http: tuple[str, ...] = ()
    env: tuple[str, ...] = ()

    @classmethod
    def from_manifest(cls, manifest: Mapping[str, Any]) -> Capabilities:
        raw = manifest.get("capabilities", {}) or {}
        if not isinstance(raw, Mapping):
            raise CapabilityDeniedError("capabilities must be an object")

        def _strings(key: str) -> tuple[str, ...]:
            values = raw.get(key, []) or []
            if not isinstance(values, list | tuple):
                raise CapabilityDeniedError(f"capabilities.{key} must be a list")
            out = [str(v).strip() for v in values if str(v).strip()]
            return tuple(out)

        return cls(
            fs_read=_strings("fs_read"),
            fs_write=_strings("fs_write"),
            http=_strings("http"),
            env=_strings("env"),
        )


def _normalise_guest_path(path: str) -> str:
    """Normalise a WASM-side POSIX path to an absolute, dot-free form."""
    text = str(path).replace("\\", "/").strip()
    if not text:
        raise CapabilityDeniedError("empty path")
    if "\x00" in text:
        raise CapabilityDeniedError("NUL byte in path")
    # Grants are absolute guest paths. A relative path is ambiguous about
    # which root it resolves under — fail closed instead of normalising it
    # into an absolute path that might accidentally match a grant.
    if not text.startswith("/"):
        raise CapabilityDeniedError(f"path must be absolute: {path}")
    # Reject traversal BEFORE normalisation so "../../etc" cannot collapse
    # into an allowed prefix.
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise CapabilityDeniedError(f"path traversal is not allowed: {path}")
    return "/" + "/".join(parts)


def _matches_pattern(path: str, pattern: str) -> bool:
    """Glob match with a recursive ``**`` extension for path segments.

    ``fnmatch`` treats ``*`` as matching ``/`` too, which would let
    ``/src/*.py`` cover nested files. We therefore match per segment:
    ``**`` spans any number of segments, ``*`` stays within one segment.
    """
    p_parts = [p for p in path.split("/") if p]
    g_parts = [p for p in pattern.replace("\\", "/").split("/") if p]
    if not g_parts:
        return False

    def _walk(pi: int, gi: int) -> bool:
        if gi == len(g_parts):
            return pi == len(p_parts)
        seg = g_parts[gi]
        if seg == "**":
            for skip in range(pi, len(p_parts) + 1):
                if _walk(skip, gi + 1):
                    return True
            return False
        if pi >= len(p_parts):
            return False
        if not fnmatch.fnmatchcase(p_parts[pi], seg):
            return False
        return _walk(pi + 1, gi + 1)

    return _walk(0, 0)


def path_allowed(path: str, patterns: tuple[str, ...]) -> bool:
    """True when ``path`` matches at least one declared glob pattern."""
    try:
        normalised = _normalise_guest_path(path)
    except CapabilityDeniedError:
        return False
    return any(_matches_pattern(normalised, pattern) for pattern in patterns)


def require_path(path: str, patterns: tuple[str, ...], *, action: str) -> str:
    """Return the normalised path, or raise ``CapabilityDenied``."""
    normalised = _normalise_guest_path(path)
    if not any(_matches_pattern(normalised, pattern) for pattern in patterns):
        raise CapabilityDeniedError(f"{action} denied for '{path}': no matching grant")
    return normalised


def require_url(url: str, prefixes: tuple[str, ...]) -> str:
    """Validate a URL against declared prefixes (exact scheme://host/path prefix)."""
    text = str(url).strip()
    if not text:
        raise CapabilityDeniedError("empty URL")
    if any(ch in text for ch in ("\x00", "\n", "\r")):
        raise CapabilityDeniedError("control character in URL")
    lowered = text.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        raise CapabilityDeniedError(f"unsupported URL scheme: {url}")
    for prefix in prefixes:
        if text.startswith(prefix):
            return text
    raise CapabilityDeniedError(f"HTTP GET denied for '{url}': no matching grant")


def require_env(name: str, allowed: tuple[str, ...]) -> str:
    """Validate an environment variable name against the declared list."""
    key = str(name).strip()
    if not key or "=" in key or "\x00" in key:
        raise CapabilityDeniedError(f"invalid environment variable name: {name!r}")
    if key not in allowed:
        raise CapabilityDeniedError(f"env read denied for '{key}': no matching grant")
    return key


def preopen_roots(patterns: tuple[str, ...], project_root: Path) -> tuple[tuple[Path, str], ...]:
    """Derive WASI preopen pairs ``(host_dir, guest_path)`` from globs.

    We take the longest literal directory prefix before the first glob meta
    character. A pattern with no literal prefix (e.g. ``**``) is REFUSED —
    a plugin must name a concrete root, otherwise the whole project would be
    exposed. This is the directory-level backstop; the glob itself is still
    enforced by :func:`require_path` on host-function calls.
    """
    root = project_root.resolve()
    seen: dict[str, tuple[Path, str]] = {}
    for pattern in patterns:
        text = pattern.replace("\\", "/").strip()
        segments = [s for s in text.split("/") if s]
        literal: list[str] = []
        for seg in segments:
            if any(ch in seg for ch in "*?["):
                break
            literal.append(seg)
        if not literal:
            # Absolute root grant ("/**") is intentionally refused: preopen
            # must be a directory the plugin explicitly named.
            raise CapabilityDeniedError(f"cannot derive a safe preopen root from '{pattern}'")
        guest = "/" + "/".join(literal)
        host = root.joinpath(*literal)
        try:
            resolved = host.resolve()
        except (OSError, RuntimeError) as exc:
            raise CapabilityDeniedError(f"invalid preopen root for '{pattern}': {exc}") from exc
        if resolved != root and root not in resolved.parents:
            raise PathOutOfBoundsError(f"preopen root '{pattern}' escapes the project directory")
        # WASI preopen only accepts directories. File-level grants (e.g.
        # "/data.txt") are still enforced by host_read_file's glob check;
        # skip them here instead of failing the whole invocation.
        if not resolved.is_dir():
            continue
        seen.setdefault(guest, (resolved, guest))
    return tuple(sorted(seen.values(), key=lambda pair: pair[1]))


__all__ = [
    "Capabilities",
    "CapabilityDeniedError",
    "CapabilityDenied",
    "path_allowed",
    "preopen_roots",
    "require_env",
    "require_path",
    "require_url",
]

# Backward-compatible alias used by early SDK drafts.
CapabilityDenied = CapabilityDeniedError
