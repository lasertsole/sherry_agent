"""Unit tests for the bounded transient-lock retry in ``pub_base.sqlite_store``.

The best-effort SQLite writers (subagent registry upsert, steering queue
``mark_consumed``, evidence-ledger insert) all treat a lost write as a warning
and move on. SQLite's busy handler is unfair, so under a same-loop writer burst
one statement can still surface ``database is locked`` after the 5 s
busy_timeout — exactly what the GIC run logged 8 times. The retry only covers
that transient refusal; every other error must propagate unchanged.
"""

import sqlite3

import pytest

from agent.tools.pub_base import sqlite_store

pytestmark = [pytest.mark.unit]

#: Two zero delays → three attempts, without the production backoff sleeps.
_NO_DELAY = (0.0, 0.0)


def test_is_locked_error_matches_only_the_lock_message():
    assert sqlite_store.is_locked_error(sqlite3.OperationalError("database is locked"))
    assert sqlite_store.is_locked_error(sqlite3.OperationalError("database table is locked: todos"))
    assert not sqlite_store.is_locked_error(sqlite3.OperationalError("no such table: todos"))
    assert not sqlite_store.is_locked_error(ValueError("database is locked"))


def test_sync_retry_recovers_from_a_transient_lock():
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert sqlite_store.retry_on_locked_sync(operation, delays=_NO_DELAY) == "ok"
    assert len(calls) == 3


def test_sync_retry_does_not_swallow_other_errors():
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        raise sqlite3.OperationalError("attempt to write a readonly database")

    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        sqlite_store.retry_on_locked_sync(operation, delays=_NO_DELAY)
    assert len(calls) == 1


def test_sync_retry_gives_up_after_the_bounded_attempts():
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        sqlite_store.retry_on_locked_sync(operation, delays=_NO_DELAY)
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_async_retry_recovers_from_a_transient_lock():
    calls: list[int] = []

    async def operation() -> str:
        calls.append(1)
        if len(calls) < 2:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert await sqlite_store.retry_on_locked(operation, delays=_NO_DELAY) == "ok"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_async_retry_does_not_swallow_other_errors():
    calls: list[int] = []

    async def operation() -> str:
        calls.append(1)
        raise sqlite3.OperationalError("no such table: pending_injections")

    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        await sqlite_store.retry_on_locked(operation, delays=_NO_DELAY)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_async_retry_gives_up_after_the_bounded_attempts():
    calls: list[int] = []

    async def operation() -> str:
        calls.append(1)
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        await sqlite_store.retry_on_locked(operation, delays=_NO_DELAY)
    assert len(calls) == 3
