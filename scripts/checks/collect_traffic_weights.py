"""Collect recent tool traffic weights from the trajectory SQLite database.

The risk registry is intentionally static, but real traffic tells us which
modules deserve attention. This script reads (never writes) the trajectory DB,
counts ``tool_start`` events from the last 30 days by ``tool_name``, maps each
name to a source module via ``tool_module_map.json`` and emits
``traffic_weights.json`` as ``{module: {calls, share}}``.

A missing or unreadable database is normal (a fresh checkout has no traffic):
the script writes empty weights and exits 0. ``--update-weights`` is an
explicit flag for refreshing the checked-in weights file; the default output
path is that same file, so a plain invocation is already read-only with
respect to the database.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MAP = REPO_ROOT / "scripts" / "checks" / "tool_module_map.json"
DEFAULT_OUTPUT = REPO_ROOT / "scripts" / "checks" / "traffic_weights.json"


def default_db_path() -> Path:
    """Return the trajectory DB path, reusing ``config.path.SESSIONS_DIR``.

    The import is deferred and guarded so this script also works in a bare
    environment that has not installed the backend's config dependencies.
    """
    try:
        from config.path import SESSIONS_DIR

        return Path(SESSIONS_DIR) / "trajectory.db"
    except Exception:
        return REPO_ROOT / "workspace" / "sessions" / "trajectory.db"


def load_module_map(path: Path) -> dict[str, str]:
    """Load ``{tool_name: module_path}``; an absent map yields no mappings."""
    path = Path(path)
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    tools = payload.get("tools") if isinstance(payload, dict) else None
    if not isinstance(tools, dict):
        raise ValueError("tool module map has no 'tools' object")
    return {str(key): str(value) for key, value in tools.items()}


def _tool_name(payload_json: str | None, summary: str | None) -> str:
    """Extract a tool name from one trajectory row's payload or summary."""
    if payload_json:
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            payload = {}
        name = payload.get("tool_name") if isinstance(payload, dict) else None
        if name:
            return str(name)
    return str(summary or "")


def collect(
    db_path: Path,
    module_map: dict[str, str],
    *,
    days: int = 30,
    now: datetime | None = None,
) -> dict[str, int]:
    """Count tool calls per module over the trailing ``days`` window.

    The database is opened strictly read-only (SQLite URI ``mode=ro``): a
    missing file, a missing table or an unreadable DB yields an empty result.
    """
    db_path = Path(db_path)
    if not db_path.is_file():
        return {}
    cutoff = (now or datetime.now()) - timedelta(days=days)
    cutoff_text = cutoff.isoformat(timespec="milliseconds")
    quoted = quote(str(db_path.resolve()), safe="/")
    try:
        connection = sqlite3.connect(f"file:{quoted}?mode=ro", uri=True)
        try:
            table = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='trajectory_events'"
            ).fetchone()
            if not table:
                return {}
            rows = connection.execute(
                "SELECT payload_json, summary FROM trajectory_events "
                "WHERE kind='tool_start' AND ts >= ?",
                (cutoff_text,),
            ).fetchall()
        finally:
            connection.close()
    except (sqlite3.Error, OSError):
        return {}

    counts: dict[str, int] = {}
    for payload_json, summary in rows:
        tool = _tool_name(payload_json, summary)
        module = module_map.get(tool)
        if module is None and "__" in tool:
            module = module_map.get(tool.rsplit("__", 1)[-1])
        if module is None:
            module = "unmapped"
        counts[module] = counts.get(module, 0) + 1
    return counts


def to_weights(counts: dict[str, int]) -> dict[str, dict]:
    """Turn raw call counts into ``{module: {calls, share}}`` weights."""
    total = sum(counts.values())
    return {
        module: {"calls": calls, "share": round(calls / total, 6) if total else 0.0}
        for module, calls in sorted(counts.items())
    }


def write_weights(path: Path, weights: dict[str, dict]) -> None:
    """Persist weights as deterministic, pretty JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(weights, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    """Run the traffic weight collector."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", nargs="?", type=Path, default=None, help="path to trajectory.db")
    parser.add_argument("--map", dest="map_path", type=Path, default=DEFAULT_MAP)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument(
        "--update-weights",
        action="store_true",
        help="write the weights file (the default behaviour)",
    )
    args = parser.parse_args(argv)

    try:
        module_map = load_module_map(args.map_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"traffic weights FAILED — bad module map: {exc}", file=sys.stderr)
        return 1

    db_path = args.db if args.db is not None else default_db_path()
    counts = collect(db_path, module_map, days=args.days)
    weights = to_weights(counts)
    write_weights(args.output, weights)
    print(
        f"traffic weights: {len(weights)} modules, {sum(counts.values())} calls (source {db_path})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
