"""Virtual-path mapping for per-session private planning notes."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from config import path as config_path

_SAFE_RE = re.compile(r"[^a-zA-Z0-9._/\-]")
_SESSION_RE = re.compile(r"[^a-zA-Z0-9._-]")

MAX_FILE_BYTES = 1_000_000  # 1 MB per file


def plan_notes_root() -> Path:
    """Return the global notes root under ``APP_HOME``."""
    return Path(config_path.APP_HOME) / "plan_notes"


def plan_notes_dir(session_id: str) -> Path:
    """Return the sanitized per-session notes directory."""
    safe = _SESSION_RE.sub("-", str(session_id or "").strip())[:64]
    if not safe or safe in (".", ".."):
        safe = "unnamed-session"
    return plan_notes_root() / safe


def virtual_to_real(session_id: str, virtual_path: str) -> Path:
    """Map a virtual notes path into the session's notes directory.

    Leading slashes are ignored, unsafe characters are replaced, and any
    ``..`` segment or resolution outside the session's notes directory is
    rejected.
    """
    raw = str(virtual_path or "").strip().lstrip("/")
    cleaned = _SAFE_RE.sub("-", raw)
    if not cleaned:
        raise ValueError("path is required")
    parts = cleaned.split("/")
    if ".." in parts:
        raise ValueError("path traversal not allowed")
    notes_dir = plan_notes_dir(session_id)
    candidate = notes_dir / cleaned
    try:
        root = notes_dir.resolve()
        resolved = candidate.resolve()
    except OSError as exc:
        raise ValueError(f"invalid path: {exc}") from exc
    if resolved != root and root not in resolved.parents:
        raise ValueError("path traversal not allowed")
    return candidate


def note_files(session_id: str) -> list[Path]:
    """List every regular notes file for the session (any extension)."""
    notes_dir = plan_notes_dir(session_id)
    if not notes_dir.is_dir():
        return []
    try:
        root = notes_dir.resolve()
    except OSError:
        return []
    files: list[Path] = []
    for path in notes_dir.rglob("*"):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if root not in resolved.parents:
            continue
        files.append(path)
    return sorted(files, key=lambda p: p.relative_to(notes_dir).as_posix())


def remove_plan_notes_dir(session_id: str) -> bool:
    """Remove a session's notes directory; return whether it existed."""
    if not str(session_id or "").strip():
        return False
    target = plan_notes_dir(session_id)
    if not target.exists():
        return False
    shutil.rmtree(target)
    return True
