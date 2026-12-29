"""Thread-safe in-memory store for SubagentRunRecord instances using a dict with lock-based access.

The dict holds the *live* view of every run this process knows about, so
terminal records are evicted once the cache outgrows :data:`_MAX_RETAINED_RUNS`
(oldest first; the sweeper has already persisted them to SQLite, and readers
that miss fall back to the disk registry). Without the cap a long-lived process
grows the dict without bound: the dev database held ~7.8k runs.
"""

import threading
from collections import OrderedDict

from loguru import logger

from config.features import SUBAGENT_INFRA
from ..types.registry import ExecutionStatus, SubagentRunRecord

# threading.Lock is the correct primitive here (not asyncio.Lock): the registry
# is touched from the event loop AND from sweeper/persist threads, and every
# critical section below is sync and never awaits — asyncio.Lock is loop-bound,
# not thread-safe, and unusable from these sync accessors.
_lock = threading.Lock()
#: Insertion-ordered so the eviction pass can drop the oldest terminal runs.
_runs: "OrderedDict[str, SubagentRunRecord]" = OrderedDict()
#: Upper bound on retained records (config-driven).
_MAX_RETAINED_RUNS: int = SUBAGENT_INFRA["registry_max_retained_runs"]


def _is_terminal(run: SubagentRunRecord) -> bool:
    """Whether the run reached a final state (safe to evict from memory).

    Compared against the ENUM, not string literals: ``ExecutionStatus`` holds
    ``pending / running / interrupted / terminal``, so the older literal set
    (``COMPLETED``, ``FAILED``, …) matched nothing and the cap below never
    evicted — the process grew until the dev DB held thousands of runs.
    """
    return getattr(getattr(run, "execution", None), "status", None) == ExecutionStatus.TERMINAL


def _evict_overflow() -> None:
    """Drop the oldest terminal records until the dict fits the cap (lock held)."""
    if len(_runs) <= _MAX_RETAINED_RUNS:
        return
    for run_id in list(_runs.keys()):
        if len(_runs) <= _MAX_RETAINED_RUNS:
            break
        if _is_terminal(_runs[run_id]):
            del _runs[run_id]


def _became_terminal(previous: SubagentRunRecord | None, current: SubagentRunRecord) -> bool:
    """Whether this mutation is the run's transition INTO the terminal state."""
    if current.execution.status != ExecutionStatus.TERMINAL:
        return False
    return previous is None or previous.execution.status != ExecutionStatus.TERMINAL


def _publish_settled(run: SubagentRunRecord) -> None:
    """Tell completion waiters that this run is settled (fail-open).

    This module is the single in-memory write door every terminal transition
    passes through, so publication lives here rather than at each call site.
    A publication failure must never break a registry write: a missed
    notification only costs a waiter its bounded fallback poll.
    """
    try:
        from .completion_events import notify_run_terminal

        notify_run_terminal(run.child_session_key, run.run_id)
    except Exception:  # noqa: BLE001 - notification is a hint, never a hard dependency
        logger.debug(
            "registry memory: settle notification failed for child={}",
            run.child_session_key,
            exc_info=True,
        )


def get(run_id: str) -> SubagentRunRecord | None:
    """Return the run record for the given ID, or None if not found."""
    with _lock:
        return _runs.get(run_id)


def set_run(run: SubagentRunRecord) -> None:
    """Insert or replace a run record keyed by run_id."""
    with _lock:
        previous = _runs.get(run.run_id)
        _runs[run.run_id] = run
        _runs.move_to_end(run.run_id)
        _evict_overflow()
        settle_now = _became_terminal(previous, run)
    if settle_now:
        _publish_settled(run)


def set_run_durable(run: SubagentRunRecord) -> None:
    """``set_run`` + an immediate SQLite mirror.

    Used by DELIVERY transitions: those are the last fact a run produces, and
    they used to reach disk only through the 30 s periodic flush — a crash in
    that window left SQLite saying TERMINAL+PENDING, which has no retry path,
    so the completed result was lost forever. The hot paths (per-tool-call
    updates) keep the plain in-memory setter.
    """
    set_run(run)
    from . import store_sqlite

    store_sqlite.upsert_run_sync(run)


def delete(run_id: str) -> SubagentRunRecord | None:
    """Remove and return a run record, or None if it did not exist."""
    with _lock:
        run = _runs.pop(run_id, None)
    if run is not None:
        # ``wait_all`` treats an absent run as settled, so a deletion settles
        # every waiter that was still waiting on this child key.
        _publish_settled(run)
    return run


def update(run_id: str, **kwargs) -> SubagentRunRecord | None:
    """Atomically update fields on an existing run record; returns the updated record or None."""
    with _lock:
        run = _runs.get(run_id)
        if run is None:
            return None
        updated = run.model_copy(update=kwargs)
        _runs[run_id] = updated
        settle_now = _became_terminal(run, updated)
    if settle_now:
        _publish_settled(updated)
    return updated


def snapshot() -> dict[str, SubagentRunRecord]:
    """Return a shallow copy of all run records, suitable for persistence."""
    with _lock:
        return dict(_runs)


def values() -> list[SubagentRunRecord]:
    """Return a list of all run records."""
    with _lock:
        return list(_runs.values())


def size() -> int:
    """Return the number of stored run records."""
    with _lock:
        return len(_runs)


def clear() -> None:
    """Remove all run records from memory.

    Every subscriber is woken: with no records, every run reads as settled.
    """
    with _lock:
        had_runs = bool(_runs)
        _runs.clear()
    if had_runs:
        try:
            from .completion_events import notify_all_terminal

            notify_all_terminal()
        except Exception:  # noqa: BLE001 - notification is a hint
            logger.debug("registry memory: clear notification failed", exc_info=True)


def find_by_child_session_key(child_session_key: str) -> SubagentRunRecord | None:
    """Find the LATEST run record by child_session_key.

    A linear-chain child session has one run per step, so the newest
    generation is the active/current run for that session.
    """
    runs = find_runs_by_child_session_key(child_session_key)
    return runs[-1] if runs else None


def find_runs_by_child_session_key(child_session_key: str) -> list[SubagentRunRecord]:
    """All runs sharing a child_session_key, ordered oldest -> newest."""
    with _lock:
        matching = [run for run in _runs.values() if run.child_session_key == child_session_key]
    return sorted(matching, key=lambda run: (run.generation, run.execution.started_at or 0.0))
