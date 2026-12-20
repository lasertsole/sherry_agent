"""Team-identity log scope and boot primer for host turns."""

from __future__ import annotations

from typing import Any

import pytest
from loguru import logger

import runtime
from runtime import StateKey, state_register_mem
from runtime.session.team_scope import prime_team_ids_into_mem, team_log_scope

pytestmark = [pytest.mark.unit]

SESSION = "team-scope-session"


class FakeRegisterDB:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def set_state(self, session_id: str, key: Any, value: Any) -> None:
        self.rows.setdefault(session_id, {})[str(key)] = value

    def get_state(self, session_id: str, key: Any, default: Any = None) -> Any:
        return self.rows.get(session_id, {}).get(str(key), default)

    def get_all_session_ids(self) -> list[str]:
        return list(self.rows)


@pytest.fixture(autouse=True)
def _clean_mem():
    state_register_mem.clear_session(SESSION)
    yield
    state_register_mem.clear_session(SESSION)


def _capture_probe() -> list[Any]:
    records: list[Any] = []

    def sink(message):
        if message.record["message"] == "team scope probe":
            records.append(message.record)

    handle = logger.add(sink, level="INFO")
    try:
        with team_log_scope(SESSION):
            logger.info("team scope probe")
    finally:
        logger.remove(handle)
    return records


def test_team_log_scope_binds_bound_team():
    state_register_mem.set_state(SESSION, StateKey.TEAM_ID, "team-x")

    records = _capture_probe()

    assert records and records[0]["extra"]["team_id"] == "team-x"


def test_team_log_scope_is_noop_for_unbound_session():
    records = _capture_probe()

    assert records and "team_id" not in records[0]["extra"]


def test_prime_team_ids_into_mem_warms_and_is_idempotent(monkeypatch):
    fake = FakeRegisterDB()
    fake.set_state(SESSION, StateKey.TEAM_ID, "team-persisted")
    monkeypatch.setattr(runtime, "state_register_db", fake)

    assert prime_team_ids_into_mem() == 1
    assert state_register_mem.get_state(SESSION, StateKey.TEAM_ID) == "team-persisted"
    assert prime_team_ids_into_mem() == 0


def test_prime_team_ids_into_mem_ignores_blank_values(monkeypatch):
    fake = FakeRegisterDB()
    fake.set_state(SESSION, StateKey.TEAM_ID, "   ")
    monkeypatch.setattr(runtime, "state_register_db", fake)

    assert prime_team_ids_into_mem() == 0
    assert state_register_mem.get_state(SESSION, StateKey.TEAM_ID) is None
