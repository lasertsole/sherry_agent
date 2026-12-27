"""LANE/expert identity: run records carry expert_id/team_id/label and survive restore.

The three fields are advisory business identity for log filtering and registry
queries. They must be optional (backward compatible), persist in the JSON blob
with no schema migration, and never block a spawn when lookup fails.
"""

from __future__ import annotations

import pytest

from agent.tools.subagent.registry import clear as clear_registry
from agent.tools.subagent.registry import get_run, state as registry_state, store_sqlite
from agent.tools.subagent.registry.run_manager import register_run
from agent.tools.subagent.spawn.core import _resolve_requester_team_id
from agent.tools.subagent.types.registry import SubagentRunRecord
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean():
    clear_registry()
    yield
    clear_registry()


def _register(**kwargs):
    params = dict(
        child_session_key="agent:main:subagent:abc",
        requester_session_key="agent:main:session:requester",
        task="identity probe",
    )
    params.update(kwargs)
    return register_run(**params)


def test_register_run_persists_expert_and_team():
    run = _register(expert_id="alice", team_id="team-x", label="t-0123456789abcdef")
    stored = get_run(run.run_id)
    assert stored is not None
    assert stored.expert_id == "alice"
    assert stored.team_id == "team-x"
    assert stored.label == "t-0123456789abcdef"


def test_identity_fields_default_to_none():
    run = _register()
    assert run.expert_id is None and run.team_id is None and run.label is None


def test_identity_survives_json_roundtrip():
    """store_sqlite persists model_dump_json(); fields must ride along."""
    run = _register(expert_id="bob", team_id="team-y")
    restored = SubagentRunRecord.model_validate_json(run.model_dump_json())
    assert restored.expert_id == "bob"
    assert restored.team_id == "team-y"


def test_identity_survives_sqlite_restore(tmp_path, monkeypatch):
    monkeypatch.setattr(store_sqlite, "_DB_PATH", tmp_path / "registry.db")
    monkeypatch.setattr(store_sqlite, "_initialized", False)
    monkeypatch.setattr(store_sqlite, "_sync_tables_ready", False)
    monkeypatch.setattr(registry_state, "_restore_done", False)
    clear_registry()
    run = _register(expert_id="carol", team_id="team-z")
    clear_registry()  # drop in-memory state; only SQLite holds it now

    import asyncio

    asyncio.run(registry_state.restore_runs_from_disk())

    restored = get_run(run.run_id)
    assert restored is not None
    assert restored.expert_id == "carol"
    assert restored.team_id == "team-z"


def test_resolve_requester_team_prefixed_to_bare(monkeypatch):
    """Prefixed requester keys normalize to bare before the mem/DB lookup."""
    from agent.tools.subagent.registry import session_keys

    monkeypatch.setattr(session_keys, "normalize_session_key", lambda key: "bare-session")
    state_register_mem.set_state("bare-session", StateKey.TEAM_ID, "team-bound")
    try:
        assert _resolve_requester_team_id("agent:main:session:bare-session") == "team-bound"
    finally:
        state_register_mem.clear_session("bare-session")


def test_resolve_requester_team_fail_open():
    assert _resolve_requester_team_id("agent:main:session:never-bound") is None


def test_subagent_log_extra_carries_business_ids():
    from agent.tools.subagent.spawn.lifecycle import _subagent_log_extra

    run = _register(expert_id="alice", team_id="team-x", label="t-0123456789abcdef")
    extra = _subagent_log_extra(run)
    assert extra["agent"] == "subagent"
    assert extra["parent_session_id"] == run.requester_session_key
    assert extra["expert_id"] == "alice"
    assert extra["team_id"] == "team-x"
    assert extra["label"] == "t-0123456789abcdef"


def test_subagent_log_extra_omits_unset_ids():
    from agent.tools.subagent.spawn.lifecycle import _subagent_log_extra

    extra = _subagent_log_extra(_register())
    assert "expert_id" not in extra and "team_id" not in extra and "label" not in extra


def test_registered_run_log_line_has_business_ids():
    """The registration line is the fact at spawn time; text IDs stay greppable."""
    from loguru import logger

    records: list = []

    def sink(message):
        records.append(message.record)

    handle = logger.add(sink, level="INFO")
    try:
        _register(expert_id="dave", team_id="team-w", label="ticket-1")
    finally:
        logger.remove(handle)

    reg = [r for r in records if "Registered subagent run" in r["message"]]
    assert reg
    text = reg[-1]["message"]
    assert "expert=dave" in text and "team=team-w" in text and "label=ticket-1" in text
