"""Process-local fork compression snapshot cache for TaskFlow branch forks.

Branch-point forks normally copy the predecessor child's full checkpoint
messages into every branch child.  When that inherited context is large, each
branch child independently triggers its own summarization.  This module
prepares one compressed **fork-only** snapshot per predecessor session, cached
in-process and shared by all sibling branches.  The predecessor checkpoint and
context are never modified.
"""

from __future__ import annotations

import asyncio
import copy
import threading
import weakref
from collections import OrderedDict
from typing import TYPE_CHECKING, Any, cast

from loguru import logger

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage

#: Fork-time compression starts at the smaller of 60% of the window and
#: ``window - 2 * max_output`` (leaving room for the reply and next turn).
_FORK_COMPRESSION_TRIGGER_RATIO = 0.60

#: Bounded process-local cache; old entries are evicted LRU-style.  The cache
#: is an optimisation only — a miss simply falls back to the raw fork messages.
_MAX_CACHE_ENTRIES = 32


class _ForkSnapshotCache:
    """Bounded LRU cache of compressed fork snapshots, keyed by parent session."""

    def __init__(self, max_entries: int = _MAX_CACHE_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._entries: OrderedDict[str, list[BaseMessage]] = OrderedDict()
        self._guard = threading.Lock()
        self._locks: weakref.WeakValueDictionary[tuple[int, str], asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._locks_guard = threading.Lock()

    def lock_for(self, key: str) -> asyncio.Lock:
        """A per-parent lock scoped to the current event loop."""
        lock_key = (id(asyncio.get_running_loop()), key)
        with self._locks_guard:
            lock = self._locks.get(lock_key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[lock_key] = lock
            return lock

    def has(self, key: str) -> bool:
        with self._guard:
            if key not in self._entries:
                return False
            self._entries.move_to_end(key)
            return True

    def get(self, key: str) -> list[BaseMessage] | None:
        with self._guard:
            messages = self._entries.get(key)
            if messages is None:
                return None
            self._entries.move_to_end(key)
            return list(messages)

    def put(self, key: str, messages: list[BaseMessage]) -> None:
        with self._guard:
            self._entries[key] = list(messages)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self, key: str) -> bool:
        with self._guard:
            return self._entries.pop(key, None) is not None

    def clear_all(self) -> None:
        with self._guard:
            self._entries.clear()


_CACHE = _ForkSnapshotCache()


def _positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _fork_compression_threshold(context_window: int, max_output: int | None) -> int:
    """Return the fork compression threshold; 0 means \"do not compress\".

    The threshold is ``min(int(context_window * 0.60),
    context_window - 2 * max_output)``.  An unset/zero output cap keeps the
    60% bound; an extreme output cap leaves no input budget, so the threshold
    clamps to 1 with a warning.
    """
    try:
        window = int(context_window or 0)
    except (TypeError, ValueError):
        window = 0
    if window <= 0:
        return 0
    ratio_bound = max(1, int(window * _FORK_COMPRESSION_TRIGGER_RATIO))
    try:
        output = int(max_output or 0)
    except (TypeError, ValueError):
        output = 0
    if output <= 0:
        return ratio_bound
    output_bound = window - 2 * output
    if output_bound <= 0:
        logger.warning(
            "fork compression threshold: window={} max_output={} leaves no input "
            "budget; clamping to 1",
            window,
            output,
        )
        return 1
    return max(1, min(ratio_bound, output_bound))


def resolve_fork_context_window(parent_session_key: str) -> int:
    """The fork source session's effective context window (0 when unknown)."""
    try:
        from agent.middlewares.summarization.core import Summarization
        from models.LLMs.main_llm import max_tokens as main_llm_max_tokens

        probe = Summarization(
            model=None,
            main_llm_context_window=int(main_llm_max_tokens or 0),
        )
        return max(0, int(probe._session_context_window(parent_session_key) or 0))
    except Exception:  # noqa: BLE001 - fail-open: no window means no compression
        logger.debug("fork snapshot: context window resolution failed", exc_info=True)
        return 0


def resolve_fork_max_output(parent_session_key: str) -> int | None:
    """The fork source model's effective output cap (process default fallback)."""
    try:
        from runtime import StateKey, state_register_mem

        override = state_register_mem.get_state(
            parent_session_key, StateKey.EXPERT_CONFIG_OVERRIDE, None
        )
        if isinstance(override, dict):
            value = _positive_int(override.get("max_output_tokens"))
            if value is not None:
                return value
    except Exception:  # noqa: BLE001
        logger.debug("fork snapshot: expert output cap read failed", exc_info=True)

    try:
        from agent.tools.subagent.registry.queries import find_runs_by_child_session_key

        runs = find_runs_by_child_session_key(parent_session_key)
        if runs:
            latest = max(
                runs,
                key=lambda run: (
                    int(getattr(run, "generation", 0) or 0),
                    float(getattr(getattr(run, "execution", None), "started_at", 0.0) or 0.0),
                ),
            )
            value = _positive_int(getattr(latest, "max_output_tokens", None))
            if value is not None:
                return value
    except Exception:  # noqa: BLE001
        logger.debug("fork snapshot: child run output cap read failed", exc_info=True)

    try:
        from models.LLMs.main_llm import get_max_output_tokens

        return _positive_int(get_max_output_tokens())
    except Exception:  # noqa: BLE001
        return None


def _build_fork_summarizer(parent_session_key: str) -> Any:
    """Build a Summarization instance matching the fork source session."""
    from agent.middlewares.summarization.background_scaffold import _build_session_model
    from agent.middlewares.summarization.core import Summarization
    from models.LLMs.main_llm import max_tokens as main_llm_max_tokens

    model = _build_session_model(parent_session_key)
    return Summarization(
        model=model,
        main_llm_context_window=int(main_llm_max_tokens or 0),
        need_update_system_prompt=False,
    )


def _clone_messages(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Return independent message copies for one branch child.

    A shallow list copy would share the message objects across siblings; the
    child's ``MessagePersistenceMiddleware`` mutates ``additional_kwargs``
    (the in-process ``_db_persisted`` marker), which would make later branches
    skip persisting inherited rows.  Copy each message so branches stay
    independent.
    """
    clones: list[BaseMessage] = []
    for message in messages:
        copy_fn = getattr(message, "model_copy", None)
        if callable(copy_fn):
            try:
                clones.append(cast("BaseMessage", copy_fn(deep=True)))
                continue
            except Exception:  # noqa: BLE001 - fall back to deepcopy below
                logger.debug("fork snapshot: message model_copy failed", exc_info=True)
        try:
            clones.append(cast("BaseMessage", copy.deepcopy(message)))
        except Exception:  # noqa: BLE001 - last-resort share (rare custom message)
            clones.append(message)
    return clones


async def prepare_fork_snapshot(
    parent_session_key: str,
    *,
    context_window: int,
    max_output: int | None,
) -> bool:
    """Prepare and cache one compressed fork-only snapshot for a parent.

    Returns True when a snapshot is available (newly built or reused), False
    when compression is unnecessary or failed (the caller then forks the raw
    parent messages, preserving fail-open behavior).
    """
    key = str(parent_session_key or "").strip()
    if not key:
        return False
    if _CACHE.has(key):
        return True

    threshold = _fork_compression_threshold(context_window, max_output)
    if threshold <= 0:
        return False

    async with _CACHE.lock_for(key):
        if _CACHE.has(key):
            return True
        try:
            from agent.fork import build_fork_messages

            inherited = list(await build_fork_messages(key, skip_inherited_marks=True))
        except Exception:  # noqa: BLE001 - fail-open to the raw fork path
            logger.warning("fork snapshot: parent message read failed for {}", key, exc_info=True)
            return False
        if not inherited:
            return False

        try:
            from pub.func.message.estimate_msg_tokens import estimate_messages_tokens

            current_tokens = int(estimate_messages_tokens(inherited, reported_tokens=0))
        except Exception:  # noqa: BLE001 - unknown usage cannot trigger compression
            logger.warning("fork snapshot: token estimate failed for {}", key, exc_info=True)
            return False
        if current_tokens < threshold:
            return False

        try:
            from langchain.agents.middleware import ModelRequest

            summarizer = _build_fork_summarizer(key)
            if context_window and int(context_window) > 0:
                try:
                    setattr(summarizer, "_main_llm_context_window", int(context_window))
                except Exception:  # noqa: BLE001
                    logger.debug("fork snapshot: window alignment skipped", exc_info=True)
            # Snapshot generation is not a parent compaction: suppress the
            # parent-session compression reviews/bookkeeping side effects.
            try:
                setattr(summarizer, "_fire_compression_reviews", lambda *_a, **_k: None)
                setattr(summarizer, "_record_compression", lambda *_a, **_k: None)
            except Exception:  # noqa: BLE001
                logger.debug("fork snapshot: review/bookkeeping suppression skipped", exc_info=True)
            request = ModelRequest(
                model=summarizer._model,
                messages=cast(Any, list(inherited)),
                state=cast(Any, {"session_id": key, "messages": list(inherited)}),
            )
            compressed_request = await summarizer._aapply_compression_under_lock(request, key)
            compressed = list(compressed_request.messages)
        except Exception:  # noqa: BLE001 - any failure falls back to raw parent messages
            logger.warning(
                "fork snapshot: compression failed for {}; using raw fork messages",
                key,
                exc_info=True,
            )
            return False
        if not compressed:
            logger.warning("fork snapshot: compression returned no messages for {}", key)
            return False

        _CACHE.put(key, compressed)
        logger.info(
            "fork snapshot prepared: parent={} tokens={} threshold={} messages {}->{}",
            key,
            current_tokens,
            threshold,
            len(inherited),
            len(compressed),
        )
        return True


async def get_branch_fork_messages(parent_session_key: str) -> list[BaseMessage]:
    """Return cached snapshot copies for a branch, or fall back to raw fork messages."""
    key = str(parent_session_key or "").strip()
    if key:
        cached = _CACHE.get(key)
        if cached is not None:
            return _clone_messages(cached)
    from agent.fork import build_fork_messages

    return await build_fork_messages(key, skip_inherited_marks=True)


def clear_fork_snapshot(parent_session_key: str) -> bool:
    """Drop one parent's cached fork snapshot; return whether one existed."""
    key = str(parent_session_key or "").strip()
    if not key:
        return False
    return _CACHE.clear(key)


def clear_all_fork_snapshots() -> None:
    """Drop every cached fork snapshot (test/process-maintenance helper)."""
    _CACHE.clear_all()
