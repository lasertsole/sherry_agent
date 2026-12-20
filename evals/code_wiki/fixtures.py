"""Minimal code_intel SQLite index fixture for the code-wiki eval suite.

No real agent is run. The fixture writes the handful of tables that
``export_wiki_from_index`` reads (symbols plus call/import/inherit/mixin edges),
so the real deterministic exporter can be exercised end to end in a temp dir.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

GOLD_MODULES: tuple[str, ...] = ("agent", "tools", "server", "config")


@dataclass(frozen=True)
class SymbolSpec:
    """One indexed symbol (name/kind/path/language)."""

    name: str
    kind: str
    file_path: str
    language: str = "python"


SYMBOLS: tuple[SymbolSpec, ...] = (
    SymbolSpec("AgentCore", "class", "agent/core.py"),
    SymbolSpec("Planner", "class", "agent/planner.py"),
    SymbolSpec("Runner", "class", "agent/runner.py"),
    SymbolSpec("dispatch", "function", "agent/dispatch.py"),
    SymbolSpec("step", "function", "agent/step.py"),
    SymbolSpec("run", "function", "agent/run.py"),
    SymbolSpec("ToolRegistry", "class", "tools/registry.py"),
    SymbolSpec("FileTool", "class", "tools/file_tool.py"),
    SymbolSpec("ShellTool", "class", "tools/shell_tool.py"),
    SymbolSpec("register", "function", "tools/register.py"),
    SymbolSpec("invoke", "function", "tools/invoke.py"),
    SymbolSpec("list", "function", "tools/list_tools.py"),
    SymbolSpec("ServerApp", "class", "server/app.py"),
    SymbolSpec("Router", "class", "server/router.py"),
    SymbolSpec("Handler", "class", "server/handler.py"),
    SymbolSpec("start", "function", "server/start.py"),
    SymbolSpec("stop", "function", "server/stop.py"),
    SymbolSpec("get", "function", "server/get.py"),
    SymbolSpec("Settings", "class", "config/settings.py"),
    SymbolSpec("Loader", "class", "config/loader.py"),
    SymbolSpec("FeatureFlags", "class", "config/flags.py"),
    SymbolSpec("load", "function", "config/load.py"),
    SymbolSpec("dump", "function", "config/dump.py"),
    SymbolSpec("set", "function", "config/set.py"),
)

CALL_EDGES: tuple[tuple[str, str], ...] = (
    ("run", "dispatch"),
    ("run", "step"),
    ("run", "invoke"),
    ("run", "register"),
    ("run", "start"),
    ("run", "stop"),
    ("run", "list"),
    ("run", "load"),
    ("run", "get"),
    ("dispatch", "step"),
    ("invoke", "FileTool"),
    ("start", "Handler"),
    ("load", "Settings"),
    ("set", "FeatureFlags"),
)

IMPORT_EDGES: tuple[tuple[str, str], ...] = (
    ("AgentCore", "Planner"),
    ("Planner", "ToolRegistry"),
    ("ServerApp", "Router"),
    ("Router", "Handler"),
    ("Settings", "Loader"),
)

INHERIT_EDGES: tuple[tuple[str, str], ...] = (
    ("FileTool", "ToolRegistry"),
    ("ShellTool", "ToolRegistry"),
    ("Handler", "Router"),
    ("Loader", "Settings"),
)

MIXIN_EDGES: tuple[tuple[str, str], ...] = (("ServerApp", "FeatureFlags"),)

GOLD_SYMBOLS: tuple[str, ...] = tuple(spec.name for spec in SYMBOLS)


def build_index_db(path: Path) -> Path:
    """Create the minimal code_intel SQLite database at *path* and return it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            """
            CREATE TABLE symbols (
                id INTEGER PRIMARY KEY,
                name TEXT,
                kind TEXT,
                file_path TEXT,
                line_start INTEGER,
                language TEXT
            );
            CREATE TABLE call_edges (id INTEGER PRIMARY KEY, caller_id INTEGER, callee_id INTEGER);
            CREATE TABLE import_edges (
                id INTEGER PRIMARY KEY, importer_id INTEGER, imported_id INTEGER
            );
            CREATE TABLE inherit_edges (
                id INTEGER PRIMARY KEY, child_id INTEGER, parent_id INTEGER
            );
            CREATE TABLE mixin_edges (id INTEGER PRIMARY KEY, host_id INTEGER, mixin_id INTEGER);
            """
        )
        by_name = {spec.name: index for index, spec in enumerate(SYMBOLS, start=1)}
        conn.executemany(
            "INSERT INTO symbols (id, name, kind, file_path, line_start, language) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (index, spec.name, spec.kind, spec.file_path, index * 10, spec.language)
                for index, spec in enumerate(SYMBOLS, start=1)
            ],
        )
        for table, src_col, dst_col, edges in (
            ("call_edges", "caller_id", "callee_id", CALL_EDGES),
            ("import_edges", "importer_id", "imported_id", IMPORT_EDGES),
            ("inherit_edges", "child_id", "parent_id", INHERIT_EDGES),
            ("mixin_edges", "host_id", "mixin_id", MIXIN_EDGES),
        ):
            conn.executemany(
                f"INSERT INTO {table} ({src_col}, {dst_col}) VALUES (?, ?)",  # noqa: S608
                [(by_name[src], by_name[dst]) for src, dst in edges],
            )
        conn.commit()
    finally:
        conn.close()
    return path


def top_dirs(db_path: Path) -> tuple[str, ...]:
    """Read distinct top-level directories from an index database."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT DISTINCT substr(file_path, 1, instr(file_path || '/', '/') - 1) "
            "FROM symbols ORDER BY 1"
        ).fetchall()
    finally:
        conn.close()
    return tuple(str(row[0]) for row in rows if row[0])


__all__ = [
    "CALL_EDGES",
    "GOLD_MODULES",
    "GOLD_SYMBOLS",
    "IMPORT_EDGES",
    "INHERIT_EDGES",
    "MIXIN_EDGES",
    "SYMBOLS",
    "SymbolSpec",
    "build_index_db",
    "top_dirs",
]
