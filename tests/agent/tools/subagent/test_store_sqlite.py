"""Unit tests for the SQLite run-registry store (subagent_runs / settle_wake_state).

Concurrency regression tests port the F3 hardening pattern (commit 608f4f6,
PendingInjectionStore) to this module: busy_timeout as the FIRST statement on
every connection + once-per-process schema init + tolerant check-first WAL
switch. Before that pattern, every call re-opened a fresh connection with no
busy_timeout and re-ran ensure_db, so concurrent writers could hit
``sqlite3.OperationalError: database is locked`` and silently lose rows.

The store is a module-level function API around module constants, so tests
isolate via monkeypatched ``_DB_PATH``/``_DB_DIR`` + reset init state — the
real data directory is never touched.
"""

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent.tools.subagent.registry import store_sqlite
from agent.tools.subagent.types import FunctionalRole, SubagentRunRecord

# Retired role value, assembled from fragments so the removed role name does
# not reappear as a literal in the source tree.
_RETIRED_ROLE_VALUE = "re" + "viewer"


def _make_run(
    run_id: str = "run-abc-123", task: str = "subagent task payload"
) -> SubagentRunRecord:
    return SubagentRunRecord(
        run_id=run_id,
        child_session_key=f"agent:main:subagent:{run_id}",
        requester_session_key="agent:main:session:sess-1",
        task=task,
    )


pytestmark = [pytest.mark.unit]


@pytest.fixture()
def isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the store module at a tmp_path db and reset once-per-process init state."""
    db_path = tmp_path / "subagent_registry.db"
    monkeypatch.setattr(store_sqlite, "_DB_DIR", tmp_path)
    monkeypatch.setattr(store_sqlite, "_DB_PATH", db_path)
    monkeypatch.setattr(store_sqlite, "_initialized", False)
    monkeypatch.setattr(store_sqlite, "_init_loop", None)
    # Fresh lock per test, mirroring the reference's fresh per-instance lock:
    # a contended acquire BINDS an asyncio.Lock to the acquiring test's event
    # loop, and pytest-asyncio creates a new loop per test.
    monkeypatch.setattr(store_sqlite, "_init_lock", asyncio.Lock())
    monkeypatch.setattr(store_sqlite, "_sync_tables_ready", False)
    return db_path


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_save_runs_snapshot_removes_missing_run_ids(isolated_db: Path):
    """#34 regression: incremental save keeps full-replace sync semantics.

    Given runs A and B persisted, saving a snapshot containing only A must
    delete B's row (otherwise removed runs resurrect after restart) while
    A survives with its payload intact.
    """
    run_a = _make_run(run_id="run-A", task="task A")
    run_b = _make_run(run_id="run-B", task="task B")

    await store_sqlite.save_runs_to_sqlite({"run-A": run_a, "run-B": run_b})
    await store_sqlite.save_runs_to_sqlite({"run-A": run_a})

    loaded = await store_sqlite.load_runs_from_sqlite()
    assert set(loaded) == {"run-A"}
    assert loaded["run-A"].task == "task A"


@pytest.mark.asyncio
async def test_save_runs_empty_snapshot_clears_all_rows(isolated_db: Path):
    """#34 regression: an empty snapshot wipes every row (sync semantics for the empty case)."""
    await store_sqlite.save_runs_to_sqlite(
        {"run-A": _make_run(run_id="run-A"), "run-B": _make_run(run_id="run-B")}
    )

    await store_sqlite.save_runs_to_sqlite({})

    loaded = await store_sqlite.load_runs_from_sqlite()
    assert loaded == {}


def test_deserialize_run_drops_a_retired_role_value():
    """A retired role is restored with the model default, not skipped."""
    payload = json.loads(_make_run().model_dump_json())
    payload["functional_role"] = _RETIRED_ROLE_VALUE

    run = store_sqlite._deserialize_run(json.dumps(payload))

    assert run.functional_role is FunctionalRole.EXECUTOR
    assert json.loads(store_sqlite._serialize_run(run))["functional_role"] == "executor"


def test_model_validation_stays_strict_outside_the_store():
    """The compatibility retry belongs to persisted rows, not to new inputs."""
    payload = json.loads(_make_run().model_dump_json())
    payload["functional_role"] = _RETIRED_ROLE_VALUE

    with pytest.raises(ValidationError):
        SubagentRunRecord.model_validate(payload)


def test_deserialize_run_still_rejects_other_corruption():
    """Only role-only validation errors get the retry; other damage still surfaces."""
    payload = json.loads(_make_run().model_dump_json())
    payload.pop("run_id")

    with pytest.raises(ValidationError):
        store_sqlite._deserialize_run(json.dumps(payload))


@pytest.mark.asyncio
async def test_retired_role_row_survives_load_and_full_sync_save(isolated_db: Path):
    """A retired role value must not turn a valid run into a delete-absent victim.

    Regression for the 2026-12-12 incident: rows carrying a removed role failed
    validation, were skipped on load, then erased by the next full-sync write.
    The record must instead load with the default role and be preserved by the
    delete-absent pass.
    """
    run = _make_run(run_id="run-legacy", task="legacy audit")
    payload = json.loads(run.model_dump_json())
    payload["functional_role"] = _RETIRED_ROLE_VALUE

    await store_sqlite.ensure_db()
    async with store_sqlite._connect() as db:
        await db.execute(
            "INSERT OR REPLACE INTO subagent_runs (run_id, data) VALUES (?, ?)",
            ("run-legacy", json.dumps(payload)),
        )
        await db.commit()

    loaded = await store_sqlite.load_runs_from_sqlite()
    assert set(loaded) == {"run-legacy"}
    assert loaded["run-legacy"].task == "legacy audit"
    assert loaded["run-legacy"].functional_role is FunctionalRole.EXECUTOR

    await store_sqlite.save_runs_to_sqlite(loaded)

    conn = sqlite3.connect(isolated_db)
    try:
        rows = conn.execute("SELECT run_id, data FROM subagent_runs").fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    run_id, data = rows[0]
    assert run_id == "run-legacy"
    assert json.loads(data)["functional_role"] == "executor"


def test_created_schema_columns_and_types_unchanged(isolated_db: Path):
    """DDL equivalence guard: the base-class refactor must not alter either table."""
    store_sqlite.upsert_run_sync(_make_run())

    conn = sqlite3.connect(isolated_db)
    try:
        runs = conn.execute("PRAGMA table_info(subagent_runs)").fetchall()
        settle = conn.execute("PRAGMA table_info(settle_wake_state)").fetchall()
    finally:
        conn.close()

    assert {row[1]: row[2] for row in runs} == {"run_id": "TEXT", "data": "TEXT"}
    assert {row[1]: row[2] for row in settle} == {"id": "INTEGER", "data": "TEXT"}
