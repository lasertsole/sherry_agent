"""scripts/trace_bug.py: ledger/log merge, bug pick, and structured report."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts import trace_bug

pytestmark = [pytest.mark.unit]


def _trajectory_db(path: Path, rows: list[tuple]) -> Path:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE trajectory_events (event_id TEXT PRIMARY KEY, session_id TEXT, "
            "turn_id TEXT, seq INTEGER, ts TEXT, kind TEXT, is_error INTEGER, "
            "summary TEXT, payload_json TEXT)"
        )
        connection.executemany("INSERT INTO trajectory_events VALUES (?,?,?,?,?,?,?,?,?)", rows)
        connection.commit()
    finally:
        connection.close()
    return path


def _log_line(session_id: str, message: str, *, level: str = "INFO", ts: float = 1.0) -> str:
    return json.dumps(
        {
            "text": f"{message}\n",
            "record": {
                "extra": {"session_id": session_id},
                "time": {"repr": "", "timestamp": ts},
                "level": {"icon": "", "name": level, "no": 20},
                "name": "agent.middlewares.test",
                "message": message,
            },
        },
        ensure_ascii=False,
    )


def test_load_trajectory_reads_rows_in_sequence(tmp_path: Path):
    db = _trajectory_db(
        tmp_path / "trajectory.db",
        [
            (
                "e2",
                "s1",
                "t1",
                2,
                "2026-01-01T00:00:02.000",
                "tool_start",
                0,
                "terminal",
                json.dumps({"tool_name": "terminal", "args": {"command": "ls"}}),
            ),
            ("e1", "s1", "t1", 1, "2026-01-01T00:00:01.000", "turn_start", 0, "turn_start", "{}"),
            ("e3", "other", "t1", 3, "2026-01-01T00:00:03.000", "tool_start", 0, "x", "{}"),
        ],
    )

    rows = trace_bug.load_trajectory("s1", db)

    assert [row["seq"] for row in rows] == [1, 2]
    assert rows[1]["payload"]["args"] == {"command": "ls"}


def test_load_logs_keeps_own_context_and_mentions_only(tmp_path: Path):
    log_dir = tmp_path / "json"
    log_dir.mkdir()
    (log_dir / "json_20260101_1.log").write_text(
        "\n".join(
            [
                _log_line("s1", "own line", ts=2.0),
                _log_line("other", "unrelated", ts=3.0),
                _log_line("other", "spawned for s1", ts=4.0),
                _log_line("other", "spawned for s9", ts=5.0),
                # A PREFIX of the queried id must not leak into this timeline.
                _log_line("s1x", "own line of s1x", ts=6.0),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    records = trace_bug.load_logs("s1", log_dir.parent)

    assert [record["message"] for record in records] == ["own line", "spawned for s1"]


def test_load_handoffs_accepts_the_prefixed_requester(tmp_path: Path):
    db = tmp_path / "registry.db"
    connection = sqlite3.connect(db)
    try:
        connection.execute("CREATE TABLE subagent_runs (run_id TEXT, data TEXT)")
        connection.execute(
            "INSERT INTO subagent_runs VALUES (?, ?)",
            (
                "r1",
                json.dumps(
                    {
                        "run_id": "r1",
                        "requester_session_key": "agent:main:session:s1",
                        "completion": {"handoff": {"success_steps": ["a"]}},
                    }
                ),
            ),
        )
        connection.commit()
    finally:
        connection.close()

    handoffs = trace_bug.load_handoffs("s1", db)

    assert handoffs[0]["handoff"] == {"success_steps": ["a"]}


def test_report_counts_compactions_and_classifies_writable_dirs():
    entries = trace_bug.merge_timeline(
        [
            {"ts": 1.0, "kind": "compact", "is_error": False, "summary": "", "payload": {}},
            {
                "ts": 2.0,
                "kind": "tool_start",
                "is_error": False,
                "summary": "terminal",
                "payload": {"args": {"command": "write"}},
            },
            {"ts": 3.0, "kind": "tool_end", "is_error": True, "summary": "terminal", "payload": {}},
        ],
        [
            {
                "ts": 3.0,
                "level": "ERROR",
                "name": "terminal",
                "message": "ToolException: Write rejected: outside writable_dirs",
                "exception": "",
                "extra": {},
            }
        ],
    )

    index = trace_bug._first_bug_index(entries, None)
    report = trace_bug.build_report(
        "s1", entries, index, handoffs=[], dirty_paths=["stage_game/project.godot"]
    )

    assert report["bug_type"] == "writable_dirs_false_positive"
    assert report["context"]["compression_count_before_bug"] == 1
    assert report["context"]["tool_calls_before_bug"] == 1
    assert report["tool_call"]["name"] == "terminal"


def test_main_json_returns_zero_when_a_bug_matches(tmp_path: Path, capsys):
    db = _trajectory_db(
        tmp_path / "trajectory.db",
        [
            ("e2", "s1", "t1", 2, "2026-01-01T00:00:02.000", "tool_start", 0, "terminal", "{}"),
            ("e3", "s1", "t1", 3, "2026-01-01T00:00:03.000", "tool_end", 1, "terminal", "{}"),
        ],
    )

    code = trace_bug.main(
        [
            "s1",
            "--json",
            "--trajectory-db",
            str(db),
            "--log-dir",
            str(tmp_path / "missing"),
            "--registry-db",
            str(tmp_path / "missing.db"),
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["session_id"] == "s1"
    assert report["bug_type"] == "unknown"


def test_main_reports_not_found_without_any_error(tmp_path: Path, capsys):
    db = _trajectory_db(
        tmp_path / "trajectory.db",
        [("e1", "s1", "t1", 1, "2026-01-01T00:00:01.000", "turn_start", 0, "turn_start", "{}")],
    )

    code = trace_bug.main(
        [
            "s1",
            "--json",
            "--trajectory-db",
            str(db),
            "--log-dir",
            str(tmp_path / "missing"),
            "--registry-db",
            str(tmp_path / "missing.db"),
        ]
    )

    assert code == 1
    assert json.loads(capsys.readouterr().out)["bug_type"] == "not_found"
