"""Default tool-result injector builders."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from langchain_core.messages import ToolMessage

__all__ = [
    "build_hook_context",
    "build_multi_file_patch_hint",
    "clear_hook_context",
    "clear_multi_file_patch_hint",
    "stash_hook_context",
]

#: Hook ``additionalContext`` texts waiting for the next tool result in a
#: session. ``UserHooksMiddleware`` is inner to the enrichment middleware, so
#: it stashes while the handler runs; the injector drains immediately after.
_PENDING_HOOK_CONTEXT: dict[str, list[str]] = defaultdict(list)


def stash_hook_context(session_id: str, text: str) -> None:
    """Queue one PostToolUse hook's ``additionalContext`` for the result."""
    if session_id and isinstance(text, str) and text.strip():
        _PENDING_HOOK_CONTEXT[session_id].append(text)


def build_hook_context(
    tool_name: str,
    tool_args: dict[str, Any],
    result: ToolMessage,
    session_id: str,
) -> str | None:
    """Drain pending hook context into the tool result the model sees."""
    del tool_name, tool_args, result
    texts = _PENDING_HOOK_CONTEXT.pop(session_id, None)
    if not texts:
        return None
    return "\n".join(f"[Hook context]: {text}" for text in texts)


def clear_hook_context(session_id: str) -> None:
    """Drop a session's pending hook context (session teardown, tests)."""
    _PENDING_HOOK_CONTEXT.pop(session_id, None)


#: Later single-file patch_file paths seen in this session before a hint fires.
_PATCHED_FILES: dict[str, list[str]] = defaultdict(list)


def build_multi_file_patch_hint(
    tool_name: str,
    tool_args: dict[str, Any],
    result: ToolMessage,
    session_id: str,
) -> str | None:
    """Hint once after 2+ distinct files were patched via separate single-file calls."""
    del result
    if not session_id or tool_name != "patch_file":
        return None
    if str(tool_args.get("patch") or "").strip():
        # Multi-file patch used: this is the desired path; start a fresh episode.
        _PATCHED_FILES.pop(session_id, None)
        return None
    path = str(tool_args.get("file_path") or "").strip()
    if not path:
        return None
    files = _PATCHED_FILES[session_id]
    if path not in files:
        files.append(path)
    if len(files) > 8:
        files[:] = files[-8:]
    if len(files) < 2:
        return None
    shown = ", ".join(files[-3:])
    count = len(files)
    _PATCHED_FILES.pop(session_id, None)
    return (
        f"Hint: you patched {count} different files with separate single-file patch_file calls "
        f"({shown}). When changing multiple files in one phase, prefer ONE patch_file call with "
        'args.patch = "*** Begin Patch ... *** End Patch" (one *** Update File section per file) '
        "for a single atomic preflight."
    )


def clear_multi_file_patch_hint(session_id: str) -> None:
    """Drop a session's multi-file-patch hint state (session teardown, tests)."""
    _PATCHED_FILES.pop(session_id, None)
