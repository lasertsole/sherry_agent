"""Property test: persisted turn timestamps stay strictly increasing.

The 14-character display timestamp has only second resolution, so ordering is
carried by the internal ``ts_ms`` column. This property drives arbitrary batches
of one-message turns through the real persistence path and checks that every
batch gets a fresh, strictly larger stamp — the invariant the session list
ordering depends on.
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import given, settings, strategies as st
from langchain_core.messages import HumanMessage

from context_engine.store import core as store_core
from context_engine.store.db import build_schema_v1

pytestmark = [pytest.mark.property, pytest.mark.unit]


@settings(deadline=None, max_examples=25)
@given(contents=st.lists(st.text(min_size=1, max_size=40), min_size=1, max_size=6))
def test_turn_timestamps_strictly_increase(contents: list[str]) -> None:
    """Every batch written in sequence must receive a larger ``ts_ms``."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db = sqlite3.connect(str(Path(tmpdir) / "store.db"), check_same_thread=False)
        db.row_factory = sqlite3.Row
        build_schema_v1(db)
        tick = {"ms": 1_700_000_000_000}

        def _stamp() -> tuple[int, str]:
            tick["ms"] += 1
            return tick["ms"], "20231114000000"

        try:
            with (
                patch.object(store_core, "_db", db),
                patch.object(store_core, "_next_turn_stamp", _stamp),
            ):
                for content in contents:
                    store_core.add_messages_sync(
                        "property-session", [HumanMessage(content=content)]
                    )

            stamps = [
                row[0]
                for row in db.execute(
                    "SELECT ts_ms FROM messages WHERE session_id = ? ORDER BY turn_num",
                    ("property-session",),
                ).fetchall()
            ]
            assert len(stamps) == len(contents)
            assert all(later > earlier for earlier, later in zip(stamps, stamps[1:]))
        finally:
            db.close()
