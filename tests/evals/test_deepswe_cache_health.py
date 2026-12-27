"""Unit tests for the DeepSWE per-task cache-health metric.

The DB is a minimal ``messages`` table (no agent code involved): the analyzer
must separate dilution from real prefix loss, and attribute a break to
compression / an injection turn / nothing observable.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from evals.deepswe import cache_health

pytestmark = [pytest.mark.unit]

_SID = "evals-deepswe-task-abc123"


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "mes_memory.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE messages ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER, session_id TEXT, "
        "role TEXT, turn_num INTEGER, input_tokens INTEGER, cache_read_tokens INTEGER, "
        "origin TEXT, content TEXT, compacted INTEGER DEFAULT 0, "
        "compaction_checkpoint_id TEXT)"
    )
    con.commit()
    con.close()
    return path


def _add(
    db: Path,
    turn: int,
    *,
    inp: int | None,
    cache: int | None,
    role: str = "ai",
    session: str = _SID,
    origin: str | None = None,
    content: str = "{}",
    compacted: int = 0,
    checkpoint: str | None = None,
    ts: int | None = None,
) -> None:
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO messages (ts_ms, session_id, role, turn_num, input_tokens, "
        "cache_read_tokens, origin, content, compacted, compaction_checkpoint_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ts if ts is not None else turn * 1000,
            session,
            role,
            turn,
            inp,
            cache,
            origin,
            content,
            compacted,
            checkpoint,
        ),
    )
    con.commit()
    con.close()


def test_dilution_is_not_a_prefix_break(db: Path) -> None:
    _add(db, 1, inp=21_000, cache=20_500)
    _add(db, 2, inp=26_000, cache=21_000)

    health = cache_health.analyze(db, _SID)

    assert health["available"] is True
    assert health["prefix_breaks"] == 0
    assert health["dilution_drops"] == 1
    assert health["min_rate"] == pytest.approx(21_000 / 26_000, abs=1e-4)


def test_prefix_break_without_markers_is_unexplained(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)

    health = cache_health.analyze(db, _SID)

    assert health["prefix_breaks"] == 1
    assert health["unexplained_breaks"] == 1
    assert health["compression_breaks"] == 0
    assert health["breaks"][0]["cause"] == "unexplained"
    assert health["breaks"][0]["prefix_kept"] == pytest.approx(45_000 / 85_000, abs=1e-4)


def test_compaction_marker_attributes_the_break(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(db, 1, role="human", inp=None, cache=None, compacted=1, checkpoint="cp-1")

    health = cache_health.analyze(db, _SID)

    assert health["prefix_breaks"] == 1
    assert health["compression_breaks"] == 1
    assert health["breaks"][0]["cause"] == "compression"


def test_injection_turn_attributes_the_break(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(db, 2, role="human", inp=None, cache=None, origin="taskflow_status")

    health = cache_health.analyze(db, _SID)

    assert health["injection_breaks"] == 1
    assert health["breaks"][0]["cause"] == "injection"


def test_plan_continuation_text_attributes_the_break(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(
        db,
        2,
        role="human",
        inp=None,
        cache=None,
        origin="user",
        content="[SYSTEM DIRECTIVE: PLAN CONTINUATION]\nYour plan is NOT finished.",
    )

    health = cache_health.analyze(db, _SID)

    assert health["injection_breaks"] == 1


def test_todo_continuation_directive_attributes_the_break(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(
        db,
        2,
        role="human",
        inp=None,
        cache=None,
        origin="user",
        content="[SYSTEM DIRECTIVE: TODO CONTINUATION]\nYour plan is NOT finished.",
    )

    health = cache_health.analyze(db, _SID)

    assert health["injection_breaks"] == 1
    assert health["breaks"][0]["cause"] == "injection"


@pytest.mark.parametrize("origin", ["todo_block", "taskflow_stall", "background_tasks"])
def test_current_reminder_origins_attribute_the_break(db: Path, origin: str) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(db, 2, role="human", inp=None, cache=None, origin=origin)

    health = cache_health.analyze(db, _SID)

    assert health["injection_breaks"] == 1
    assert health["breaks"][0]["cause"] == "injection"


def test_input_shrink_attributes_truncation_as_compression(db: Path) -> None:
    # Truncation collapses the prompt (input shrinks) even when the product
    # wrote no DB compaction marker.
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=60_000, cache=45_000)

    health = cache_health.analyze(db, _SID)

    assert health["prefix_breaks"] == 1
    assert health["compression_breaks"] == 1
    assert health["unexplained_breaks"] == 0


def test_summary_marker_attributes_compression(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(
        db,
        2,
        role="ai",
        inp=None,
        cache=None,
        content="[CONTEXT COMPACTION — REFERENCE ONLY] summary",
    )

    health = cache_health.analyze(db, _SID)

    assert health["compression_breaks"] == 1


def test_old_compaction_marker_does_not_mask_a_later_break(db: Path) -> None:
    _add(db, 1, inp=10_000, cache=9_000)
    _add(db, 1, role="human", inp=None, cache=None, compacted=1, checkpoint="cp-old")
    _add(db, 50, inp=85_000, cache=84_500)
    _add(db, 51, inp=86_000, cache=45_000)

    health = cache_health.analyze(db, _SID)

    assert health["prefix_breaks"] == 1
    assert health["breaks"][0]["cause"] == "unexplained"


def test_warmup_turns_are_excluded_from_min_rate(db: Path) -> None:
    _add(db, 1, inp=100, cache=0)
    _add(db, 2, inp=21_000, cache=20_500)
    _add(db, 3, inp=26_000, cache=21_000)

    health = cache_health.analyze(db, _SID)

    assert health["min_rate"] == pytest.approx(21_000 / 26_000, abs=1e-4)


def test_other_sessions_are_ignored(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000, session="someone-else")
    _add(db, 3, inp=87_000, cache=86_000, session="someone-else")

    health = cache_health.analyze(db, _SID)

    assert health["turns"] == 1
    assert health["prefix_breaks"] == 0


def test_missing_db_is_unavailable(tmp_path: Path) -> None:
    health = cache_health.analyze(tmp_path / "nope.db", _SID)

    assert health["available"] is False
    assert "no sandbox" in health["reason"]


def test_missing_token_columns_is_unavailable(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT)")
    con.commit()
    con.close()

    health = cache_health.analyze(path, _SID)

    assert health["available"] is False
    assert "token columns" in health["reason"]


def test_summary_line_is_stable(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)

    line = cache_health.summary_line(cache_health.analyze(db, _SID))

    assert line.startswith("cache: min_rate=0.523")
    assert "prefix_breaks=1" in line
    assert "unexplained=1" in line
    assert "CLIFFS=1" in line


def test_cliff_flags_large_non_compression_break(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000, origin="taskflow_status")

    health = cache_health.analyze(db, _SID)

    assert health["cliff_count"] == 1
    cliff = health["largest_cliff"]
    assert cliff is not None
    assert cliff["turn"] == 2
    assert cliff["cause"] == "injection"
    assert cliff["rate_drop"] == pytest.approx(0.9941 - 0.5233, abs=1e-3)
    assert cliff["rate_drop"] > 0.10
    assert cliff["input_before"] == 85_000
    assert cliff["input_after"] == 86_000


def test_compression_break_is_excluded_from_cliffs(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(db, 1, role="human", inp=None, cache=None, compacted=1, checkpoint="cp-1")

    health = cache_health.analyze(db, _SID)

    assert health["prefix_breaks"] == 1
    assert health["compression_breaks"] == 1
    assert health["cliff_count"] == 0
    assert health["cliffs"] == []
    assert health["largest_cliff"] is None
    assert "CLIFFS=" not in cache_health.summary_line(health)


def test_dilution_is_excluded_from_cliffs(db: Path) -> None:
    _add(db, 1, inp=21_000, cache=20_500)
    _add(db, 2, inp=40_000, cache=21_000)

    health = cache_health.analyze(db, _SID)

    assert health["dilution_drops"] == 1
    assert health["prefix_breaks"] == 0
    assert health["cliff_count"] == 0


def test_small_prefix_break_is_not_a_cliff(db: Path) -> None:
    # Prefix lost (kept 0.8235 < 0.85), but the rate only fell ~7 points.
    _add(db, 1, inp=85_000, cache=72_000)
    _add(db, 2, inp=90_000, cache=70_000)

    health = cache_health.analyze(db, _SID)

    assert health["prefix_breaks"] == 1
    assert health["cliff_count"] == 0
    assert health["largest_cliff"] is None


def test_largest_cliff_picks_biggest_rate_drop(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=60_000)
    _add(db, 3, inp=87_000, cache=30_000)

    health = cache_health.analyze(db, _SID)

    assert health["cliff_count"] == 2
    assert health["largest_cliff"] is not None
    assert health["largest_cliff"]["turn"] == 3


def test_analyze_by_agent_separates_main_and_subagents(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)
    _add(db, 2, inp=86_000, cache=45_000)
    _add(db, 1, inp=80_000, cache=79_000, session="child_0")
    _add(db, 2, inp=82_000, cache=81_000, session="child_0")

    by_agent = cache_health.analyze_by_agent(db, _SID, ["child_0", "child_missing"])

    assert set(by_agent) == {"main", "subagent_0", "subagent_1"}
    assert by_agent["main"]["cliff_count"] == 1
    assert by_agent["subagent_0"]["available"] is True
    assert by_agent["subagent_0"]["prefix_breaks"] == 0
    assert by_agent["subagent_0"]["cliff_count"] == 0
    assert by_agent["subagent_1"]["turns"] == 0
    assert by_agent["subagent_1"]["cliff_count"] == 0


def test_analyze_by_agent_without_subagents(db: Path) -> None:
    _add(db, 1, inp=85_000, cache=84_500)

    by_agent = cache_health.analyze_by_agent(db, _SID)

    assert set(by_agent) == {"main"}
    assert by_agent["main"]["available"] is True
