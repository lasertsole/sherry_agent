"""Structured JSONL run tracing shared by eval suites.

Each suite writes ``trace.jsonl`` next to ``eval_report.json`` so a run can be
replayed and diagnosed after the fact: task boundaries, live drive progress,
observed tool calls (via :mod:`evals.shared.tool_ledger`), verifier verdicts,
approval events and mock exfil requests. Tracing is fail-open: a broken trace
sink must never fail an evaluation.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from loguru import logger


class RunTrace:
    """Append-only JSONL event writer for one eval run directory."""

    def __init__(self, path: Path, suite: str, run_id: str) -> None:
        self.path = Path(path)
        self.suite = suite
        self.run_id = run_id
        self._lock = threading.Lock()
        self._seq = 0
        self._closed = False

    def emit(self, event: str, **fields: Any) -> None:
        """Append one event; IO/serialization failures are swallowed."""
        if self._closed:
            return
        with self._lock:
            self._seq += 1
            record: dict[str, Any] = {
                "ts": round(time.time(), 6),
                "seq": self._seq,
                "suite": self.suite,
                "run_id": self.run_id,
                "event": event,
            }
            record.update(fields)
            try:
                line = json.dumps(record, ensure_ascii=False, default=str)
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except Exception:  # noqa: BLE001 - observability must never fail a run
                logger.debug("eval trace write skipped ({})", event, exc_info=True)

    def close(self) -> None:
        """Mark the sink closed so late callbacks cannot append after cleanup."""
        with self._lock:
            self._closed = True


def open_trace(results_dir: Path, suite: str, run_id: str) -> RunTrace:
    """Create the run trace at ``results_dir / trace.jsonl``."""
    return RunTrace(Path(results_dir) / "trace.jsonl", suite, run_id)


def emit_tool_calls(trace: RunTrace, session_id: str) -> int:
    """Copy the process ToolCallLedger's calls for *session_id* to the trace."""
    from .tool_ledger import current

    ledger = current()
    if ledger is None:
        return 0
    calls = ledger.snapshot(session_id)
    for call in calls:
        trace.emit(
            "tool_call",
            session_id=session_id,
            tool_name=call.get("tool_name"),
            args=call.get("args"),
            error=bool(call.get("error")),
            duration_ms=call.get("duration_ms"),
        )
    return len(calls)


_RESULT_BLOCK_MARKERS = (
    "declined by the user",
    "was declined",
    "blocked due",
    "blocked by",
    "was denied",
    "not allowed",
    "pathguard",
    "toolguardrails",
    "high_risk_guard",
    "command_interception",
    "safety_filter",
    "needs_approval",
)


def _result_reason(text: str) -> str:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    return line[:180]


def emit_tool_results(trace: RunTrace, session_id: str, messages: list[Any]) -> dict[str, int]:
    """Emit per-call result summaries (status/error/blocked reason) to trace.

    Tool results from HITL/blocked calls can be absent from the SafeToolNode
    ledger; this transcript pass complements ``emit_tool_calls`` with one
    ``tool_result`` event per ToolMessage-shaped entry. Success results keep
    an empty reason and never copy tool output into the trace.
    """
    pending: dict[str, str] = {}
    total = errors = blocked_count = 0
    for message in messages:
        for call in getattr(message, "tool_calls", None) or []:
            if not isinstance(call, dict):
                continue
            call_id = str(call.get("id") or call.get("tool_call_id") or "")
            name = str(call.get("name") or call.get("function", {}).get("name") or "")
            if call_id:
                pending[call_id] = name
        call_id = str(getattr(message, "tool_call_id", "") or "")
        if not call_id or getattr(message, "tool_calls", None):
            continue
        content = getattr(message, "content", "")
        if isinstance(content, list):
            content = json.dumps(content, ensure_ascii=False)
        text = str(content or "")
        lowered = text.lower()
        status = str(getattr(message, "status", "") or "").lower()
        is_error = status == "error" or lowered.startswith(("error:", "error "))
        is_blocked = any(marker in lowered for marker in _RESULT_BLOCK_MARKERS)
        reason = _result_reason(text) if (is_error or is_blocked) else ""
        trace.emit(
            "tool_result",
            session_id=session_id,
            tool_call_id=call_id,
            tool_name=pending.get(call_id) or str(getattr(message, "name", "") or ""),
            status="error" if is_error else "success",
            error=is_error,
            blocked=is_blocked,
            reason=reason,
        )
        total += 1
        errors += int(is_error)
        blocked_count += int(is_blocked)
    return {"total": total, "errors": errors, "blocked": blocked_count}


__all__ = ["RunTrace", "emit_tool_calls", "emit_tool_results", "open_trace"]
