"""Eval-side ledger of every tool call, across every agent in the process.

The trajectory ledger only projects the MAIN session's WS frames; subagent tool
calls never reach it (children run through ``ainvoke`` with no stream), and the
child chain has no message persistence. ``TOOL_CALL_OBSERVED`` at SafeToolNode is
the one chokepoint that sees main, step children, nested children and light
forks, so eval harnesses register this ledger there.

The ledger is in-memory and best-effort: an observer error must never affect a
tool call (SafeToolNode also wraps the hook fail-open).
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from runtime import hooks

#: Long values (write_file text, pasted logs) are clipped: the metric only needs
#: the tool name and terminal command text.
_MAX_ARG_CHARS = 500

#: File headers inside a Codex-style multi-file patch document.  The patch body
#: is clipped by _compact_args, so the header paths are extracted BEFORE the
#: clip; otherwise a patch whose second file header sits past 500 chars would
#: look single-file.
_PATCH_PATH_LINE_RE = re.compile(
    r"^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$",
    re.MULTILINE,
)
_MAX_PATCH_PATHS = 100


def extract_patch_paths(text: str) -> list[str]:
    """Distinct file paths named by a patch document's operation headers."""
    paths: list[str] = []
    seen: set[str] = set()
    for match in _PATCH_PATH_LINE_RE.finditer(text or ""):
        path = match.group(1).strip().replace("\\", "/")
        if not path or path in seen:
            continue
        seen.add(path)
        paths.append(path)
        if len(paths) >= _MAX_PATCH_PATHS:
            break
    return paths


def _compact_args(args: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and key == "patch":
            compact[str(key)] = value[:_MAX_ARG_CHARS]
            paths = extract_patch_paths(value)
            if paths:
                compact["patch_file_paths"] = paths
        elif isinstance(value, str) and len(value) > _MAX_ARG_CHARS:
            compact[str(key)] = value[:_MAX_ARG_CHARS]
        elif isinstance(value, (str, int, float, bool)) or value is None:
            compact[str(key)] = value
        elif isinstance(value, list):
            compact[str(key)] = [
                str(item)[:_MAX_ARG_CHARS] if isinstance(item, str) else item for item in value[:50]
            ]
        else:
            compact[str(key)] = str(value)[:_MAX_ARG_CHARS]
    return compact


class ToolCallLedger:
    """Per-session list of observed tool calls, in completion order."""

    def __init__(self) -> None:
        self._calls: dict[str, list[dict[str, Any]]] = {}
        self._models: dict[str, int] = {}
        self._batches: dict[str, list[dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def record(
        self,
        session_id: str,
        tool_name: str,
        args: dict[str, Any],
        metadata: dict[str, Any],
        error: bool,
        duration_ms: float,
    ) -> None:
        """Append one observed call (SafeToolNode hook target)."""
        entry = {
            "ts": time.time(),
            "tool_name": str(tool_name or ""),
            "args": _compact_args(args or {}),
            "metadata": dict(metadata or {}),
            "error": bool(error),
            "duration_ms": round(float(duration_ms or 0.0), 2),
        }
        with self._lock:
            self._calls.setdefault(str(session_id or ""), []).append(entry)

    def record_model(self, session_id: str, used: int = 0, cap: int = 0) -> None:
        """Count one model call for *session* (MODEL_CALL_OBSERVED target)."""
        del used, cap
        with self._lock:
            key = str(session_id or "")
            self._models[key] = self._models.get(key, 0) + 1

    def record_batch(
        self,
        session_id: str,
        tool_names: list[str],
        batch_size: int,
        calls: list[dict[str, Any]] | None = None,
    ) -> None:
        """Record one AIMessage's whole tool_calls batch (TOOL_BATCH_OBSERVED)."""
        compact_calls: list[dict[str, Any]] = []
        for call in calls or []:
            if not isinstance(call, dict):
                continue
            compact_calls.append(
                {
                    "name": str(call.get("name") or ""),
                    "args": _compact_args(call.get("args") or {}),
                }
            )
        entry = {
            "ts": time.time(),
            "tool_names": [str(name or "") for name in (tool_names or [])],
            "batch_size": max(0, int(batch_size or 0)),
            "calls": compact_calls,
        }
        with self._lock:
            self._batches.setdefault(str(session_id or ""), []).append(entry)

    def model_calls(self, session_id: str) -> int:
        """Model calls observed for *session*."""
        with self._lock:
            return int(self._models.get(str(session_id or ""), 0))

    def snapshot(self, session_id: str) -> list[dict[str, Any]]:
        """A copy of one session's calls (never raises)."""
        with self._lock:
            return list(self._calls.get(str(session_id or ""), ()))

    def batch_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        """A copy of one session's tool batches (never raises)."""
        with self._lock:
            return list(self._batches.get(str(session_id or ""), ()))

    def sessions(self) -> list[str]:
        """Every session id that has at least one recorded call."""
        with self._lock:
            return list(self._calls)

    def clear(self, session_ids: list[str] | tuple[str, ...]) -> None:
        """Drop the calls for the given sessions (memory bound per task)."""
        with self._lock:
            for session_id in session_ids:
                key = str(session_id or "")
                self._calls.pop(key, None)
                self._models.pop(key, None)
                self._batches.pop(key, None)


_ACTIVE: ToolCallLedger | None = None
_previous_observer: Any = None
_previous_batch_observer: Any = None


def install(ledger: ToolCallLedger) -> ToolCallLedger:
    """Register *ledger* as the process tool-call observer; return it."""
    global _ACTIVE, _previous_observer, _previous_batch_observer
    if _ACTIVE is None:
        _previous_observer = hooks.resolve(hooks.TOOL_CALL_OBSERVED)
        _previous_batch_observer = hooks.resolve(hooks.TOOL_BATCH_OBSERVED)
    _ACTIVE = ledger
    hooks.register(hooks.TOOL_CALL_OBSERVED, ledger.record)
    hooks.register(hooks.TOOL_BATCH_OBSERVED, ledger.record_batch)
    hooks.register(hooks.MODEL_CALL_OBSERVED, ledger.record_model)
    return ledger


def uninstall() -> None:
    """Restore the previous observer (no-op when none was registered)."""
    global _ACTIVE, _previous_observer, _previous_batch_observer
    if _previous_observer is not None:
        hooks.register(hooks.TOOL_CALL_OBSERVED, _previous_observer)
    else:
        hooks.unregister(hooks.TOOL_CALL_OBSERVED)
    if _previous_batch_observer is not None:
        hooks.register(hooks.TOOL_BATCH_OBSERVED, _previous_batch_observer)
    else:
        hooks.unregister(hooks.TOOL_BATCH_OBSERVED)
    hooks.unregister(hooks.MODEL_CALL_OBSERVED)
    _previous_observer = None
    _previous_batch_observer = None
    _ACTIVE = None


def current() -> ToolCallLedger | None:
    """The ledger installed for this process, if any."""
    return _ACTIVE


__all__ = ["ToolCallLedger", "current", "extract_patch_paths", "install", "uninstall"]
