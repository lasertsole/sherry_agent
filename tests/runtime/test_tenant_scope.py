"""Explicit tenant identity and tenant-scoped roots."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import runtime
from runtime import StateKey, state_register_mem
from runtime.session.tenant import (
    DEFAULT_TENANT,
    TenantError,
    bind_session_tenant,
    prime_tenant_ids_into_mem,
    resolve_tenant,
    scoped_root,
    session_tenant,
    validate_tenant,
)

pytestmark = [pytest.mark.unit]

SESSION = "tenant-scope-session"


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
def _clean_mem(monkeypatch: pytest.MonkeyPatch):
    state_register_mem.clear_session(SESSION)
    monkeypatch.setattr(runtime, "state_register_db", FakeRegisterDB())
    monkeypatch.delenv("SHERRY_TENANT", raising=False)
    yield
    state_register_mem.clear_session(SESSION)


def test_validate_tenant_defaults_and_rejects_traversal():
    assert validate_tenant(None) == DEFAULT_TENANT
    assert validate_tenant("  ") == DEFAULT_TENANT
    assert validate_tenant("tenant-A.1") == "tenant-A.1"
    with pytest.raises(TenantError):
        validate_tenant("../other")
    with pytest.raises(TenantError):
        validate_tenant("a" * 65)


def test_resolve_tenant_reads_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHERRY_TENANT", "acme")
    assert resolve_tenant() == "acme"


def test_scoped_root_keeps_default_legacy_and_separates_other_tenants(tmp_path: Path):
    base = tmp_path / "wikis"
    assert scoped_root(base, None) == base.resolve()
    assert scoped_root(base, DEFAULT_TENANT) == base.resolve()
    assert scoped_root(base, "acme") == (base / "acme").resolve()
    assert scoped_root(base, "beta") == (base / "beta").resolve()


def test_session_tenant_lazily_binds_process_tenant(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHERRY_TENANT", "acme")
    assert session_tenant(SESSION) == "acme"
    assert state_register_mem.get_state(SESSION, StateKey.TENANT_ID) == "acme"
    assert runtime.state_register_db.get_state(SESSION, StateKey.TENANT_ID) == "acme"


def test_bound_tenant_wins_over_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHERRY_TENANT", "acme")
    bind_session_tenant(SESSION, "beta")
    assert session_tenant(SESSION) == "beta"


def test_prime_tenant_ids_into_mem_warms_and_is_idempotent():
    fake = runtime.state_register_db
    fake.set_state(SESSION, StateKey.TENANT_ID, "persisted")
    assert prime_tenant_ids_into_mem() == 1
    assert state_register_mem.get_state(SESSION, StateKey.TENANT_ID) == "persisted"
    assert prime_tenant_ids_into_mem() == 0
