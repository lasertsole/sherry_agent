"""Isolate the board registry DB and attachment root per test."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_board_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from agent.tools.board import artifacts, store_sqlite

    db_path = tmp_path / "registry.db"
    monkeypatch.setattr(store_sqlite, "_DB_PATH", db_path)
    monkeypatch.setattr(store_sqlite, "_DB_DIR", tmp_path)
    monkeypatch.setattr(store_sqlite, "_initialized", False)
    monkeypatch.setattr(store_sqlite, "_init_loop", None)
    monkeypatch.setattr(store_sqlite, "_init_lock", asyncio.Lock())
    monkeypatch.setattr(store_sqlite, "_sync_tables_ready", False)
    monkeypatch.setattr(store_sqlite, "_sync_init_lock", threading.Lock())
    monkeypatch.setattr(artifacts, "resolve_registry_db_path", lambda: db_path)
    return db_path
