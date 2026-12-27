"""Trace one bug path in an agent session from the ledger, logs and run registry.

Merges three independent records into one time-ordered timeline:

* ``workspace/sessions/trajectory.db`` — the per-turn trajectory ledger (each
  tool call is one row: args from ``tool_start`` + result from ``tool_end``),
  plus ``compact`` / ``turn`` / error events;
* ``logs/output/json/json_*.log`` — loguru JSON lines, filtered to the session
  (``record.extra.session_id``) and lines that mention the session id;
* the subagent registry (``src/data/registry.db``) — the handoff payloads of
  runs requested by this session.

``--bug-pattern`` centres the timeline on the first matching line and emits a
structured report; without it the first error event is used. The report is the
shape a bug write-up needs: the tool call, the error, how much compression /
work preceded it, whether a subagent was involved, the handoff and the shadow
git dirty paths.

Usage:
    uv run --no-sync python scripts/trace_bug.py <session_id> [--bug-pattern REGEX]
        [--project-dir DIR] [--json] [--limit 40]

The script is read-only: it never writes to the ledger, logs or registry.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config.path import LOG_DIR, SESSIONS_DIR, SRC_DIR  # noqa: E402
from runtime.session.state_keys import StateKey  # noqa: E402


@dataclass
class TimelineEntry:
    """One line of the merged timeline."""

    ts: float
    source: str
    text: str
    raw: dict[str, Any] = field(default_factory=dict)


def _epoch(value: Any) -> float:
    """Best-effort epoch for a ledger ISO timestamp or a loguru float."""
    if isinstance(value, int | float):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def load_trajectory(
    session_id: str,
    db_path: Path | None = None,
    extra_session_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Ledger rows for one session (plus any child sessions), ordered by sequence."""
    path = Path(db_path or (SESSIONS_DIR / "trajectory.db"))
    if not path.is_file():
        return []
    sessions = [session_id, *sorted((extra_session_ids or set()) - {session_id})]
    placeholders = ",".join("?" for _ in sessions)
    rows: list[dict[str, Any]] = []
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            cursor = connection.execute(
                "SELECT turn_id, seq, ts, kind, is_error, summary, payload_json "
                f"FROM trajectory_events WHERE session_id IN ({placeholders}) ORDER BY ts, seq",
                tuple(sessions),
            )
            for turn_id, seq, ts, kind, is_error, summary, payload_json in cursor:
                try:
                    payload = json.loads(payload_json) if payload_json else {}
                except ValueError:
                    payload = {}
                rows.append(
                    {
                        "turn_id": turn_id,
                        "seq": seq,
                        "ts": _epoch(ts),
                        "kind": kind,
                        "is_error": bool(is_error),
                        "summary": summary or "",
                        "payload": payload,
                    }
                )
        finally:
            connection.close()
    except sqlite3.Error:
        return []
    return rows


def load_logs(
    session_id: str,
    log_dir: Path | None = None,
    extra_session_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Loguru JSON records for the session (+ children), own context + mentions.

    The mention test is TOKEN-anchored: a session id can be a prefix of another
    (``stage-3d-bughunt`` vs ``stage-3d-bughunt3``), and a plain substring test
    pulled the other session's lines into the timeline. A child session's lines
    are included when its key is passed in ``extra_session_ids`` (from handoffs).
    """
    base = Path(log_dir or LOG_DIR) / "json"
    if not base.is_dir():
        return []
    sessions = [session_id, *sorted((extra_session_ids or set()) - {session_id})]
    tokens = [re.compile(rf"(?<![\w-]){re.escape(key)}(?![\w-])") for key in sessions]
    records: list[dict[str, Any]] = []
    for path in sorted(base.glob("json_*.log")):
        try:
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line or not any(key in line for key in sessions):
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                record = payload.get("record") or {}
                extra = record.get("extra") or {}
                record_session = extra.get("session_id")
                message = str(record.get("message") or "")
                if record_session in sessions:
                    pass
                elif record_session in (None, "") and any(tok.search(line) for tok in tokens):
                    pass
                elif any(tok.search(message) for tok in tokens):
                    pass
                else:
                    continue
                time_info = record.get("time") or {}
                level = (record.get("level") or {}).get("name", "")
                records.append(
                    {
                        "ts": _epoch(time_info.get("timestamp", 0)),
                        "level": level,
                        "name": str(record.get("name") or ""),
                        "message": message,
                        "exception": payload.get("text") or "",
                        "extra": extra,
                    }
                )
    return records


def merge_timeline(
    trajectory: list[dict[str, Any]], logs: list[dict[str, Any]]
) -> list[TimelineEntry]:
    """Both sources merged by epoch, ledger first on a tie."""
    entries: list[TimelineEntry] = []
    for row in trajectory:
        args = (row.get("payload") or {}).get("args")
        head = f"tool {row['kind']}"
        if row["kind"] == "tool_start":
            head = f"tool_start name={row['summary'] or (args or {}).get('action', '')}"
        text = f"{head} error={int(row['is_error'])}"
        if args:
            text += f" args={json.dumps(args, ensure_ascii=False)[:400]}"
        if row["summary"] and row["kind"] != "tool_start":
            text += f" summary={row['summary'][:300]}"
        entries.append(TimelineEntry(row["ts"], "trajectory", text, row))
    for record in logs:
        # One log message can embed a whole child report; keep the timeline
        # readable while `raw["message"]` still holds the full text for
        # --bug-pattern matching.
        text = f"{record['level']} {record['name']}: {record['message'][:800]}"
        entries.append(TimelineEntry(record["ts"], "log", text, record))
    entries.sort(key=lambda entry: (entry.ts, 0 if entry.source == "trajectory" else 1))
    return entries


def _search_text(entry: TimelineEntry) -> str:
    """The text a --bug-pattern is matched against (full, not display-clipped)."""
    if entry.source == "log":
        return f"{entry.raw.get('level', '')} {entry.raw.get('name', '')}: {entry.raw.get('message', '')}"
    return entry.text


def _first_bug_index(entries: list[TimelineEntry], pattern: re.Pattern[str] | None) -> int:
    if pattern is not None:
        for index, entry in enumerate(entries):
            if pattern.search(_search_text(entry)):
                return index
        return -1
    # Prefer an ERROR log line: it carries the tool's message/stack, whereas the
    # trajectory row only knows is_error. Fall back to the first error row when
    # the tool failed without an ERROR line.
    for index, entry in enumerate(entries):
        if entry.source == "log" and entry.raw.get("level") in {"ERROR", "CRITICAL"}:
            return index
    for index, entry in enumerate(entries):
        if entry.source == "trajectory" and entry.raw.get("is_error"):
            return index
    return -1


def _tool_near(entries: list[TimelineEntry], index: int) -> dict[str, Any] | None:
    for entry in reversed(entries[: index + 1]):
        if entry.source == "trajectory" and entry.raw.get("kind") == "tool_start":
            return {
                "ts": entry.raw.get("ts"),
                "name": entry.raw.get("summary"),
                "args": (entry.raw.get("payload") or {}).get("args"),
            }
    return None


def _bug_type(error_text: str) -> str:
    lowered = error_text.lower()
    if "writable_dirs" in lowered or "outside writable" in lowered:
        return "writable_dirs_false_positive"
    if "handoff" in lowered or "fact check" in lowered:
        return "handoff_mismatch"
    if "compress" in lowered or "compact" in lowered:
        return "context_loss"
    if "toolexception" in lowered:
        return "tool_exception"
    return "unknown"


def load_handoffs(session_id: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Handoff payloads of runs requested by the session (registry DB).

    The registry stores the prefixed controller key
    (``agent:main:session:<id>``) while callers hold the bare id, so both forms
    are queried.
    """
    path = Path(db_path or (SRC_DIR / "data" / "registry.db"))
    if not path.is_file():
        return []
    keys = (session_id, f"agent:main:session:{session_id}")
    handoffs: list[dict[str, Any]] = []
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            cursor = connection.execute(
                "SELECT data FROM subagent_runs WHERE "
                "json_extract(data, '$.requester_session_key') IN (?, ?) OR "
                "json_extract(data, '$.child_session_key') IN (?, ?)",
                (*keys, *keys),
            )
            for (raw,) in cursor:
                try:
                    run = json.loads(raw)
                except ValueError:
                    continue
                handoff = (run.get("completion") or {}).get("handoff")
                if handoff:
                    handoffs.append(
                        {
                            "run_id": run.get("run_id"),
                            "child_session_key": run.get("child_session_key"),
                            "role": run.get("functional_role"),
                            "label": run.get("label"),
                            "expert_id": run.get("expert_id"),
                            "team_id": run.get("team_id"),
                            "handoff": handoff,
                        }
                    )
        finally:
            connection.close()
    except sqlite3.Error:
        return []
    return handoffs


def resolve_project_dir(session_id: str, db_path: Path | None = None) -> Path | None:
    """The session's bound project directory, else the configured process default.

    The default only counts when it is NOT the repository root: an unconfigured
    process works in the checkout, and reporting the checkout's dirty paths as
    the session's would be noise.
    """
    path = Path(db_path or (SRC_DIR / "data" / "state_register.db"))
    if path.is_file():
        try:
            connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                row = connection.execute(
                    "SELECT value FROM states WHERE session_id = ? AND key = ?",
                    (session_id, str(StateKey.PROJECT_DIR)),
                ).fetchone()
            finally:
                connection.close()
            if row:
                value = json.loads(row[0])
                text = str(value or "").strip()
                if text:
                    return Path(text)
        except (sqlite3.Error, TypeError, ValueError):
            pass
    try:
        from config.path import ROOT_DIR, resolve_default_project_dir

        fallback = resolve_default_project_dir()
        return fallback if fallback != ROOT_DIR else None
    except Exception:  # noqa: BLE001 - trace output is advisory
        return None


def dirty_paths_for(project_dir: Path | None) -> list[str]:
    """Shadow-git dirty paths (best-effort; the store may not exist yet)."""
    if project_dir is None:
        return []
    try:
        from agent.tools.pub_base.shadow_git import dirty_paths

        return list(dirty_paths(project_dir))
    except Exception:  # noqa: BLE001 - trace output is advisory
        return []


def build_report(
    session_id: str,
    entries: list[TimelineEntry],
    index: int,
    *,
    handoffs: list[dict[str, Any]],
    dirty_paths: list[str],
    window: int = 20,
    child_sessions: list[str] | None = None,
) -> dict[str, Any]:
    """Structured report around the first matching entry."""
    if index < 0:
        return {
            "session_id": session_id,
            "bug_type": "not_found",
            "timeline": [
                {"ts": entry.ts, "source": entry.source, "text": entry.text}
                for entry in entries[-window:]
            ],
            "handoff": handoffs,
            "dirty_paths": dirty_paths,
            "sources": {"child_sessions": child_sessions or []},
        }
    target = entries[index]
    error_text = target.text
    if target.source == "log":
        error_text = f"{target.text}\n{target.raw.get('exception') or ''}".strip()
    before = entries[: index + 1]
    compactions = sum(
        1 for entry in before if entry.source == "trajectory" and entry.raw.get("kind") == "compact"
    )
    tool_calls = sum(
        1
        for entry in before
        if entry.source == "trajectory" and entry.raw.get("kind") == "tool_start"
    )
    lo = max(0, index - window)
    hi = min(len(entries), index + window + 1)
    return {
        "session_id": session_id,
        "bug_type": _bug_type(error_text),
        "first_occurrence": target.ts,
        "first_occurrence_iso": datetime.fromtimestamp(target.ts).isoformat(timespec="milliseconds")
        if target.ts
        else "",
        "matched": target.text,
        "tool_call": _tool_near(entries, index),
        "error": error_text[:2000],
        "context": {
            "compression_count_before_bug": compactions,
            "tool_calls_before_bug": tool_calls,
            "subagent_active": bool(handoffs),
            "child_sessions": child_sessions or [],
        },
        "sources": {"child_sessions": child_sessions or []},
        "timeline": [
            {"ts": entry.ts, "source": entry.source, "text": entry.text} for entry in entries[lo:hi]
        ],
        "handoff": handoffs,
        "dirty_paths": dirty_paths,
    }


def _render_timeline(entries: list[TimelineEntry], index: int, window: int) -> str:
    lo = max(0, index - window) if index >= 0 else max(0, len(entries) - window)
    hi = min(len(entries), index + window + 1) if index >= 0 else len(entries)
    lines: list[str] = []
    for position in range(lo, hi):
        entry = entries[position]
        stamp = (
            datetime.fromtimestamp(entry.ts).strftime("%H:%M:%S.%f")[:-3]
            if entry.ts
            else "--:--:--"
        )
        marker = ">>> BUG " if position == index else ""
        lines.append(f"[{stamp}] [{entry.source}] {marker}{entry.text}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session_id")
    parser.add_argument("--bug-pattern", default=None, help="regex for the bug line")
    parser.add_argument("--project-dir", default=None, help="override the shadow-git root")
    parser.add_argument("--limit", type=int, default=20, help="timeline context rows")
    parser.add_argument("--json", action="store_true", help="print the structured report only")
    parser.add_argument("--trajectory-db", default=None)
    parser.add_argument("--log-dir", default=None)
    parser.add_argument("--registry-db", default=None)
    parser.add_argument(
        "--no-children",
        action="store_true",
        help="do not expand child sessions from handoffs (default: expand)",
    )
    args = parser.parse_args(argv)

    registry_db = Path(args.registry_db) if args.registry_db else None
    handoffs = load_handoffs(args.session_id, registry_db)
    # A child session's logs/ledger rows are keyed by its own child_session_key,
    # so a trace of the parent alone used to miss the whole subagent timeline.
    # Expand by default; --no-children restores the parent-only view.
    child_keys = sorted(
        {
            str(h["child_session_key"])
            for h in handoffs
            if h.get("child_session_key") and str(h["child_session_key"]) != args.session_id
        }
    )
    extra_session_ids: set[str] = set() if args.no_children else set(child_keys)

    pattern = re.compile(args.bug_pattern) if args.bug_pattern else None
    trajectory = load_trajectory(
        args.session_id,
        Path(args.trajectory_db) if args.trajectory_db else None,
        extra_session_ids=extra_session_ids,
    )
    logs = load_logs(
        args.session_id,
        Path(args.log_dir) if args.log_dir else None,
        extra_session_ids=extra_session_ids,
    )
    entries = merge_timeline(trajectory, logs)
    index = _first_bug_index(entries, pattern)

    project_dir = (
        Path(args.project_dir) if args.project_dir else resolve_project_dir(args.session_id)
    )
    report = build_report(
        args.session_id,
        entries,
        index,
        handoffs=handoffs,
        dirty_paths=dirty_paths_for(project_dir),
        window=max(1, args.limit),
        child_sessions=child_keys,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        return 0 if index >= 0 else 1
    print(_render_timeline(entries, index, max(1, args.limit)))
    print()
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return 0 if index >= 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
