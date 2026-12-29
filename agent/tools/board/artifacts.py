"""Board attachment staging and storage helpers."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from loguru import logger

from agent.tools.pub_base import atomic_write_bytes_no_follow
from agent.tools.pub_base.path_utils import check_writable_dir, resolve_tool_path
from agent.tools.subagent.spawn.attachments import validate_attachment_name
from config.path import resolve_registry_db_path

from . import store_sqlite
from .scope import validate_board_id, validate_task_id

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_ATTACHMENTS_PER_CALL = 20


def board_attachments_root() -> Path:
    """Root directory for board task artifacts (alongside registry.db)."""
    return Path(resolve_registry_db_path()).parent / "board_attachments"


def _safe_name(original: str, sha256: str, target_dir: Path) -> str:
    base = validate_attachment_name(original)
    if not (target_dir / base).exists():
        return base
    existing_hash = _file_sha256(target_dir / base)
    if existing_hash == sha256:
        return base
    stem, suffix = Path(base).stem, Path(base).suffix
    candidate = f"{stem}-{sha256[:8]}{suffix}"
    counter = 1
    while (target_dir / candidate).exists() and _file_sha256(target_dir / candidate) != sha256:
        candidate = f"{stem}-{sha256[:8]}-{counter}{suffix}"
        counter += 1
    return candidate


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stage_board_attachments(
    board_id: str,
    task_id: str,
    paths: list[str],
    *,
    session_id: str,
    author: str = "",
) -> dict[str, Any]:
    """Copy caller-accessible files into the board attachments directory."""
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    target_dir = board_attachments_root() / board / tid
    staged: list[dict[str, Any]] = []
    errors: list[str] = []
    for raw in list(paths or [])[:MAX_ATTACHMENTS_PER_CALL]:
        raw_text = str(raw or "").strip()
        if not raw_text:
            continue
        try:
            _root, resolved, err = resolve_tool_path(
                raw_text, session_id, "attach board artifact", mode="write"
            )
            if err is not None or resolved is None:
                errors.append(f"{raw_text}: {err or 'could not resolve path'}")
                continue
            check_writable_dir(resolved, session_id, "attach board artifact")
            if resolved.is_symlink() or not resolved.is_file():
                errors.append(f"{raw_text}: not a regular file")
                continue
            size = resolved.stat().st_size
            if size > MAX_ATTACHMENT_BYTES:
                errors.append(f"{raw_text}: exceeds {MAX_ATTACHMENT_BYTES} bytes")
                continue
            data = resolved.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            target_dir.mkdir(parents=True, exist_ok=True)
            name = _safe_name(resolved.name, digest, target_dir)
            dest = target_dir / name
            if not dest.exists() or _file_sha256(dest) != digest:
                atomic_write_bytes_no_follow(dest, data)
            row = store_sqlite.upsert_task_attachment(board, tid, name, str(dest), size, digest)
            staged.append(
                {
                    "name": row["name"],
                    "path": row["path"],
                    "bytes": row["bytes"],
                    "sha256": row["sha256"],
                }
            )
        except Exception as exc:  # noqa: BLE001 - per-path fail-open
            logger.debug("board artifact staging failed for {}: {}", raw_text, exc)
            errors.append(f"{raw_text}: {type(exc).__name__}: {exc}")
    if staged:
        existing = store_sqlite.get_task(board, tid) or {}
        artifacts = sorted(
            {
                str(p)
                for p in ((existing.get("metadata") or {}).get("artifacts") or [])
                if str(p).strip()
            }
            | {item["path"] for item in staged}
        )
        store_sqlite.merge_task_metadata(board, tid, {"artifacts": artifacts})
        store_sqlite.add_task_event(
            board,
            tid,
            "attachment",
            actor=author,
            payload={"names": [item["name"] for item in staged], "count": len(staged)},
        )
    return {"attachments": staged, "errors": errors}
