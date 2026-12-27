import asyncio
import hashlib
import json
import threading
from ..content_codec import decode_content
import context_engine.store.db as store_db
from .db import get_db
from .message_repository import MessageRepository
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Annotated, Any
from datetime import datetime, timedelta
from pydantic import Field, validate_call
from langchain_core.messages import BaseMessage

from runtime import hooks


# Lazy shared connection; created on first DB access, not at import.
# Resolved through :func:`_shared_db` so importing this module has no I/O side
# effect; the connection itself remains the process-wide ``get_db()`` singleton.
_db: store_db.ConnectionLike | None = None


def _shared_db() -> store_db.ConnectionLike:
    global _db
    if _db is None:
        _db = get_db()
    return _db


# messages-table reads live in the repository; the provider keeps resolution on
# ``_shared_db`` so the lazy connection and the ``_db`` injection seam are intact.
_message_repository = MessageRepository(_shared_db)


# Serializes the read-MAX-then-INSERT turn assignment inside
# ``add_messages``. The store runs on a single shared connection in autocommit
# mode (``isolation_level=None``), so without this lock two concurrent
# ``add_messages`` calls on the same session could both observe the same
# ``MAX(turn_num)`` and silently merge two turns into one.
_turn_assign_lock = threading.Lock()

# Strictly-increasing turn stamps. Two turns in the same second
# (or even the same millisecond) must never share a stamp, or session
# ordering (MAX(ts_ms)) ties. Same-ms calls are bumped 1ms apart.
_turn_stamp_lock = threading.Lock()
_last_turn_ms: int | None = None


def _cache_read_tokens_from_usage(response_metadata: dict[str, Any]) -> int | None:
    """Cached-prompt tokens from the provider's raw usage payload.

    langchain only normalizes the OpenAI shape (``prompt_tokens_details`` →
    ``input_token_details.cache_read``); DeepSeek reports
    ``prompt_cache_hit_tokens`` and Anthropic ``cache_read_input_tokens``, both of
    which survive verbatim in ``response_metadata["token_usage"]`` (the SDK keeps
    unknown fields). Returns None when no provider field carries the value.
    """
    usage = response_metadata.get("token_usage") or response_metadata.get("usage") or {}
    if not isinstance(usage, dict):
        return None
    nested = usage.get("prompt_tokens_details")
    candidates = [
        usage.get("prompt_cache_hit_tokens"),  # DeepSeek
        usage.get("cache_read_input_tokens"),  # Anthropic
        nested.get("cached_tokens") if isinstance(nested, dict) else None,  # OpenAI
        usage.get("cached_tokens"),  # flat variant
    ]
    for value in candidates:
        if value is not None:
            return int(value)
    return None


def _as_str_list(value: Any) -> list[str]:
    return [str(p) for p in value] if isinstance(value, list) else []


def _next_turn_stamp() -> tuple[int, str]:
    """Return (epoch-ms, 14-char display stamp) for a new turn.

    The epoch-ms value is strictly increasing across calls within this
    process: same-millisecond calls are bumped 1ms apart so session ordering
    (MAX(ts_ms)) can never tie.
    """
    global _last_turn_ms
    with _turn_stamp_lock:
        now = datetime.now()
        ms = int(now.timestamp() * 1000)
        if _last_turn_ms is not None and ms <= _last_turn_ms:
            now = datetime.fromtimestamp(_last_turn_ms / 1000) + timedelta(milliseconds=1)
            ms = int(now.timestamp() * 1000)
        _last_turn_ms = ms
    return ms, now.strftime("%Y%m%d%H%M%S")


def get_max_turn_num(session_id: str) -> int:
    """Get the maximum turn_num recorded for a session.

    Returns 0 when the session has no messages yet.
    """
    return _message_repository.max_turn_num(session_id)


def get_max_user_turn_num(session_id: str) -> int:
    """The highest ``turn_num`` among persisted USER messages (0 when none).

    Message edit is latest-only, and this is the row it may rewrite: internal
    human carriers (workspace notices, subagent completions) do not count.
    """
    return _message_repository.max_user_turn_num(session_id)


def _row_origin(msg: BaseMessage) -> str | None:
    """The explicit ``metadata.origin`` of an injected message, else ``None``.

    Every injector that wants its row rendered as a neutral system card tags the
    message it appends (``{"origin": "...", "internal": True}``): TaskIntent, the
    todo nudge, the subagent-completion carrier, the working-directory notice.
    The chat branches on this column, so it must survive into the row for AI
    carriers too — a regular model answer carries no origin and stays NULL.
    """
    meta: dict[str, Any] = getattr(msg, "metadata", None) or {}
    explicit = meta.get("origin")
    return str(explicit) if explicit is not None else None


class MessageRowBuilder(ABC):
    @abstractmethod
    def build(self, msg: BaseMessage, session_id: str) -> dict | None: ...


class AIMessageRowBuilder(MessageRowBuilder):
    def build(self, msg: BaseMessage, session_id: str) -> dict:
        # Extract model + token usage metadata for frontend display. Both
        # are optional: some providers omit them, so every lookup is
        # guarded and defaults to None.
        response_metadata: dict[str, Any] = getattr(msg, "response_metadata", None) or {}
        model_name: str | None = response_metadata.get("model_name") or response_metadata.get(
            "model"
        )
        usage_metadata: dict[str, Any] | None = getattr(msg, "usage_metadata", None)
        input_tokens: int | None = None
        output_tokens: int | None = None
        reasoning_tokens: int | None = None
        cache_read_tokens: int | None = None
        if usage_metadata:
            if usage_metadata.get("input_tokens") is not None:
                input_tokens = int(usage_metadata["input_tokens"])
            if usage_metadata.get("output_tokens") is not None:
                output_tokens = int(usage_metadata["output_tokens"])
            _details = usage_metadata.get("output_token_details") or {}
            if _details.get("reasoning_tokens") is not None:
                reasoning_tokens = int(_details["reasoning_tokens"])
            # Cached-prompt tokens (DeepSeek prompt_cache_hit_tokens, OpenAI
            # prompt_tokens_details.cached_tokens, ...) — langchain normalizes
            # them under input_token_details.cache_read. The usage panel divides
            # the session's sum by its input total for the cache hit rate.
            _in_details = usage_metadata.get("input_token_details") or {}
            if _in_details.get("cache_read") is not None:
                cache_read_tokens = int(_in_details["cache_read"])
        if cache_read_tokens is None:
            # Providers whose cache accounting langchain does not normalize
            # (DeepSeek / Anthropic) still report it in the raw usage payload.
            cache_read_tokens = _cache_read_tokens_from_usage(response_metadata)

        # Persist the chain-of-thought so the client can re-render the
        # collapsible thinking bubble after a reload. Reasoning models
        # (DeepSeek thinking, GLM thinking, R1...) carry the complete CoT
        # on the final aggregated message under
        # additional_kwargs["reasoning_content"] (the reasoning normalizer
        # emits per-chunk deltas, which langchain's chunk aggregation
        # concatenates back into the full text). The client history
        # mapping reads the `reasoning` column.
        ai_additional_kwargs: dict[str, Any] = getattr(msg, "additional_kwargs", None) or {}
        reasoning_text: str | None = ai_additional_kwargs.get("reasoning_content") or None
        finish_reason: str | None = response_metadata.get("finish_reason") or (
            response_metadata.get("stop_reason")
        )

        # Injected AI carriers declare their origin in ``metadata`` (the
        # WorkspaceNoticeMiddleware notice is one): the chat renders a non-user
        # origin as a neutral system card instead of an assistant bubble, the
        # same contract the human carriers use. A regular model answer carries no
        # origin and stays NULL (`_row_origin` returns None for it).
        origin = _row_origin(msg)

        return {
            "session_id": session_id,
            "turn_num": 0,
            "role": msg.type,
            "content": json.dumps(getattr(msg, "content", ""), ensure_ascii=False),
            "tool_call_id": None,
            "tool_calls": json.dumps(getattr(msg, "tool_calls", None), ensure_ascii=False),
            "tool_status": None,
            "tool_name": None,
            "timestamp": "",
            "ts_ms": 0,
            "finish_reason": finish_reason,
            "reasoning": reasoning_text,
            "reasoning_content": None,
            "images": None,
            "audios": None,
            "videos": None,
            "model_name": model_name,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "cache_read_tokens": cache_read_tokens,
            "tool_duration_ms": None,
            "origin": origin,
        }


class HumanMessageRowBuilder(MessageRowBuilder):
    def build(self, msg: BaseMessage, session_id: str) -> dict | None:
        additional_kwargs: dict[str, str] = getattr(msg, "additional_kwargs", {})

        # Filter out human messages produced by summarization,
        # so compressed history doesn't pollute the raw store.
        if additional_kwargs.get("lc_source", None) == "summarization":
            return None

        # Persist any media file paths declared by the multimodal processor.
        images: list[str] = _as_str_list(additional_kwargs.get("images", []))
        audios: list[str] = _as_str_list(additional_kwargs.get("audios", []))
        videos: list[str] = _as_str_list(additional_kwargs.get("videos", []))

        # Full-coverage origin tagging. The entry decides the source and stamps
        # ``metadata.origin`` (WS/channel user input -> "user", TaskIntent ->
        # "task_intent", cron queue rows -> "cron" + internal); here we persist
        # that value verbatim. The frozen subagent-completion contract built by
        # agent/tools/subagent/announce/completion_message.py (mirrors
        # _is_internal_completion in the completion-drain middleware) carries no
        # ``origin`` key, so it is mapped to its own tag: internal must be True
        # (strict bool, not merely truthy) AND provenance must be exactly
        # "subagent_completion". Every other human row is a user message, so a
        # legacy/unmarked human row also reads back as "user" (NULL = legacy
        # compatibility for rows written before this contract). Tool rows keep
        # NULL; AI rows carry an origin only when the message was injected with
        # one (see ``_row_origin``), so a model answer stays NULL.
        meta: dict[str, Any] = getattr(msg, "metadata", None) or {}
        origin: str | None = _row_origin(msg)
        if origin is None:
            if meta.get("internal") is True and meta.get("provenance") == "subagent_completion":
                origin = "subagent_completion"
            else:
                origin = "user"

        return {
            "session_id": session_id,
            "turn_num": 0,
            "role": msg.type,
            "content": json.dumps(getattr(msg, "content", ""), ensure_ascii=False),
            "tool_call_id": None,
            "tool_calls": None,
            "tool_status": None,
            "tool_name": None,
            "timestamp": "",
            "ts_ms": 0,
            "finish_reason": None,
            "reasoning": None,
            "reasoning_content": None,
            "images": json.dumps(images, ensure_ascii=False) if images else None,
            "audios": json.dumps(audios, ensure_ascii=False) if audios else None,
            "videos": json.dumps(videos, ensure_ascii=False) if videos else None,
            "model_name": None,
            "input_tokens": None,
            "output_tokens": None,
            "reasoning_tokens": None,
            "cache_read_tokens": None,
            "tool_duration_ms": None,
            "origin": origin,
        }


def _tool_duration_of(msg: BaseMessage) -> int | None:
    """The tool's measured duration (ms) off the message, or ``None``.

    Written by ``message_persistence`` at tool-return time. Values are clamped
    at 0 there; anything unparsable is treated as unknown, never as 0.
    """
    raw = (getattr(msg, "additional_kwargs", None) or {}).get("tool_duration_ms")
    if raw is None:
        return None
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return None


class ToolMessageRowBuilder(MessageRowBuilder):
    def build(self, msg: BaseMessage, session_id: str) -> dict:
        # Tool message: carry tool metadata (call id, name, execution status).
        return {
            "session_id": session_id,
            "turn_num": 0,
            "role": msg.type,
            "content": json.dumps(getattr(msg, "content", ""), ensure_ascii=False),
            "tool_call_id": getattr(msg, "tool_call_id", None),
            "tool_calls": None,
            "tool_name": getattr(msg, "name", None),
            "tool_status": getattr(msg, "status", "success"),
            # The authoritative duration: stamped by message_persistence's
            # wrap_tool_call (the moment the tool returned), copied here so the
            # history replays it. Absent (old rows, a tool that never returned)
            # stays NULL and the client shows nothing rather than 0.
            "tool_duration_ms": _tool_duration_of(msg),
            "finish_reason": None,
            "reasoning": None,
            "reasoning_content": None,
            "timestamp": "",
            "ts_ms": 0,
            "images": None,
            "audios": None,
            "videos": None,
            "model_name": None,
            "input_tokens": None,
            "output_tokens": None,
            "reasoning_tokens": None,
            "cache_read_tokens": None,
            "origin": None,
        }


# Crash-retry idempotency for message persistence. Messages
# already flushed in this process carry "_db_persisted" in additional_kwargs
# and are skipped on retry; the per-row idempotency key deduplicates at the
# storage level (partial unique index) for cross-process replay safety.
_DB_PERSISTED_KEY = "_db_persisted"

_BUILDERS: dict[str, MessageRowBuilder] = {
    "ai": AIMessageRowBuilder(),
    "human": HumanMessageRowBuilder(),
    "tool": ToolMessageRowBuilder(),
}


def get_session_leaf(session_id: str) -> int | None:
    """Current tree leaf of a session; None = no tree yet."""
    row = (
        _shared_db()
        .execute("SELECT leaf_message_id FROM session_leafs WHERE session_id = ?", (session_id,))
        .fetchone()
    )
    return row[0] if row else None


def set_session_leaf(session_id: str, leaf_message_id: int) -> None:
    _shared_db().execute(
        "INSERT INTO session_leafs (session_id, leaf_message_id, updated_at) "
        "VALUES (?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
        "leaf_message_id = excluded.leaf_message_id, updated_at = excluded.updated_at",
        (session_id, leaf_message_id, datetime.now().strftime("%Y%m%d%H%M%S")),
    )


def get_message_by_id(session_id: str, message_id: int) -> dict | None:
    # Lookup by id only: ids are globally unique (AUTOINCREMENT PK) and a fork
    # intentionally crosses session boundaries (shared tree nodes).
    row = _message_repository.get_by_id(message_id)
    return _decode_json_columns(dict(row)) if row else None


def get_message_path_to_root(session_id: str, leaf_message_id: int) -> list[dict]:
    """Walk the message tree from a leaf back to its root, oldest first."""
    path: list[dict] = []
    current_id: int | None = leaf_message_id
    seen: set[int] = set()
    while current_id is not None and current_id not in seen:
        seen.add(current_id)
        msg = get_message_by_id(session_id, current_id)
        if not msg:
            break
        path.append(msg)
        current_id = msg.get("parent_message_id")
    path.reverse()
    return path


def fork_from_message(source_session_id: str, target_message_id: int, new_session_id: str) -> None:
    """Fork at a node: the new session's leaf points at the source message —
    no message copying, the tree IS the history."""
    set_session_leaf(new_session_id, target_message_id)


def _idempotency_key(session_id: str, turn_num: int, ts_ms: int, index: int, m: BaseMessage) -> str:
    """Stable per-row key for INSERT OR IGNORE dedup."""
    payload = json.dumps(
        {
            "role": m.type,
            "content": m.content,
            "tool_call_id": getattr(m, "tool_call_id", None),
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    digest = hashlib.sha1(payload.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
    return f"{session_id}:{turn_num}:{ts_ms}:{index}:{digest}"


def _persist_batch(session_id: str, pending: list[BaseMessage]) -> None:
    """Persist one turn — the synchronous core of :func:`add_messages`.

    Runs every row builder (up to 5 ``json.dumps`` per message), the
    idempotency-key hashing and all SQLite statements. :func:`add_messages`
    awaits this through :func:`asyncio.to_thread` so the serialization and the
    DB I/O never block the event loop. Thread safety is unchanged:
    ``_turn_assign_lock`` still serializes turn assignment, ``_turn_stamp_lock``
    keeps stamps strictly increasing, and the shared connection is opened with
    ``check_same_thread=False``.
    """
    # Rows to be bulk-inserted by executemany (paired with their source message
    # so the idempotency key can be computed after the turn stamp is assigned).
    insert_rows: list[dict] = []
    paired: list[tuple[BaseMessage, dict]] = []
    for m in pending:
        builder = _BUILDERS.get(m.type)
        if builder is None:
            continue
        row = builder.build(m, session_id)
        if row is not None:
            insert_rows.append(row)
            paired.append((m, row))

    # The conversation-turn uuid comes from the server-owned contextvar via a
    # runtime hook (context_engine must not import server). Missing hook or no
    # active turn scope (bare unit test / eval) degrades to "".
    turn_id = ""
    resolver = hooks.resolve(hooks.GET_CURRENT_TURN_ID)
    if callable(resolver):
        try:
            turn_id = str(resolver() or "")
        except Exception:  # noqa: BLE001 - a hook failure must not drop a batch
            turn_id = ""

    # Assign the turn number atomically. Re-read MAX(turn_num) and
    # insert while holding the module-level lock, so two concurrent writers on
    # the same session can never observe the same MAX and silently merge two
    # turns into one. No explicit BEGIN: the connection is in autocommit mode
    # (isolation_level=None) and a concurrent reader's ``with _shared_db():`` exit would
    # commit an open transaction early — the lock is what serializes writers.
    with _turn_assign_lock:
        # Stamp here, not before row building (history-jumble race): stamping
        # inside the same critical section as the turn assignment makes
        # (stamp order == turn order) atomic, so a concurrent writer can never
        # persist turn N+1 with an earlier ts_ms than turn N.
        turn_ms, base_timestamp = _next_turn_stamp()
        current_turn = get_max_turn_num(session_id) + 1
        for index, (message, row) in enumerate(paired):
            row["turn_num"] = current_turn
            row["turn_id"] = turn_id
            row["timestamp"] = base_timestamp
            row["ts_ms"] = turn_ms
            row["idempotency_key"] = _idempotency_key(
                session_id, current_turn, turn_ms, index, message
            )
            # Emitters mark ineligible messages via
            # additional_kwargs["context_eligible"] = False (default eligible).
            row["context_eligible"] = (
                0 if message.additional_kwargs.get("context_eligible") is False else 1
            )

        # Chain the batch into the message tree. The first
        # row parents to the session's current leaf (or NULL when forking from
        # nothing); each following row chains to the previous one. Inserted
        # row-by-row (turn-sized batches) so every lastrowid is available.
        parent_id: int | None = get_session_leaf(session_id)
        for row in insert_rows:
            row["parent_message_id"] = parent_id
            cursor = _shared_db().execute(
                """
                INSERT OR IGNORE INTO messages (
                    session_id,
                    turn_num,
                    turn_id,
                    role,
                    content,
                    tool_call_id,
                    tool_calls,
                    tool_status,
                    tool_name,
                    timestamp,
                    ts_ms,
                    finish_reason,
                    reasoning,
                    reasoning_content,
                    images,
                    audios,
                    videos,
                    model_name,
                    input_tokens,
                    output_tokens,
                    reasoning_tokens,
                    cache_read_tokens,
                    tool_duration_ms,
                    origin,
                    idempotency_key,
                    context_eligible,
                    parent_message_id
                ) VALUES (
                    :session_id,
                    :turn_num,
                    :turn_id,
                    :role,
                    :content,
                    :tool_call_id,
                    :tool_calls,
                    :tool_status,
                    :tool_name,
                    :timestamp,
                    :ts_ms,
                    :finish_reason,
                    :reasoning,
                    :reasoning_content,
                    :images,
                    :audios,
                    :videos,
                    :model_name,
                    :input_tokens,
                    :output_tokens,
                    :reasoning_tokens,
                    :cache_read_tokens,
                    :tool_duration_ms,
                    :origin,
                    :idempotency_key,
                    :context_eligible,
                    :parent_message_id
                )
                """,
                row,
            )
            if cursor.lastrowid:
                parent_id = cursor.lastrowid

        if parent_id is not None:
            set_session_leaf(session_id, parent_id)

    # Mark the batch as flushed so an in-process retry of
    # the same message list is skipped instead of double-written.
    for message in pending:
        message.additional_kwargs[_DB_PERSISTED_KEY] = True
        # Carry the same identifiers on the in-memory object, so compression
        # and search paths can group by conversation turn without a DB read.
        message.additional_kwargs["turn_num"] = current_turn
        message.additional_kwargs["turn_id"] = turn_id

    # No-op in autocommit mode; kept so the batch also commits as one unit if
    # the connection ever switches to implicit-transaction mode.
    _shared_db().commit()


async def add_messages(session_id: str, messages: list[BaseMessage]) -> None:
    """Persist a batch of LangChain messages as a new turn in the messages table.

    All messages passed in one call share the same (auto-incremented) turn_num
    and a single timestamp derived from the current time. Serialization and
    SQLite I/O are offloaded to a worker thread; turn assignment,
    stamps, FTS triggers and exception behavior are identical to the previous
    on-loop implementation.

    Args:
        session_id: The session these messages belong to.
        messages: The LangChain BaseMessage list (human / ai / tool roles).
    """
    pending = _filter_pending(messages)
    if not pending:
        return

    # Run the whole persistence core (row builders → json.dumps,
    # idempotency hashing, locked turn assignment, INSERTs) on a worker thread.
    # The module locks make the offload safe, and the awaited call keeps
    # exception propagation identical to the previous on-loop implementation.
    await asyncio.to_thread(_persist_batch, session_id, pending)


def add_messages_sync(session_id: str, messages: list[BaseMessage]) -> None:
    """Synchronous twin of :func:`add_messages` (sync compression path).

    Identical filtering and persistence core, called directly on the current
    thread instead of through ``asyncio.to_thread``. Kept as a separate entry
    point so the sync compaction path (which has no event loop to await on)
    can flush the discarded prefix without spawning a loop.
    """
    pending = _filter_pending(messages)
    if not pending:
        return
    _persist_batch(session_id, pending)


def is_message_persisted(message: BaseMessage) -> bool:
    """True when this process already flushed the message (in-process marker)."""
    return bool(getattr(message, "additional_kwargs", {}).get(_DB_PERSISTED_KEY))


def _filter_pending(messages: list[BaseMessage] | None) -> list[BaseMessage]:
    """Return the messages a persistence call would actually write.

    Early exit when there is nothing to persist. Skip
    messages this process already flushed (crash-retry dedup). Unknown roles
    are skipped before the dedup probe: message-like objects without a
    registered builder (EC-01 add_messages bounds) are not required to carry
    ``additional_kwargs`` at all.
    """
    if messages is None or len(messages) == 0:
        return []
    pending: list[BaseMessage] = []
    for m in messages:
        if getattr(m, "type", None) not in _BUILDERS:
            continue
        if is_message_persisted(m):
            continue
        pending.append(m)
    return pending


# ---------------------------------------------------------------------------
# Persistent watermark: message ids already flushed to the messages table.
#
# ``turn_num``/``ts_ms`` are regenerated on every ``add_messages`` call, so the
# per-row idempotency key cannot dedup a re-flush of the same message objects
# across process restarts (the in-process ``_db_persisted`` marker is lost when
# the graph state is deserialized from the checkpointer). This table is the
# cross-restart watermark: a (session_id, message_id) tombstone written after a
# successful flush. Message ids are assigned by the LangGraph ``add_messages``
# reducer and serialized in every checkpoint, so the same message restored
# after a restart carries the same id and is filtered out before the second
# write. ``INSERT OR IGNORE`` under the primary key makes the mark idempotent;
# lookups are served by the primary-key index.
# ---------------------------------------------------------------------------

# SQLite's default SQLITE_MAX_VARIABLE_NUMBER is 999; stay well below it so a
# batched IN-query never trips the limit.
_WATERMARK_QUERY_CHUNK = 400


def filter_persisted_message_ids(session_id: str, message_ids: Sequence[str]) -> set[str]:
    """Return the subset of ``message_ids`` already tombstoned for the session."""
    unique = list(dict.fromkeys(mid for mid in message_ids if mid))
    if not unique:
        return set()
    found: set[str] = set()
    for start in range(0, len(unique), _WATERMARK_QUERY_CHUNK):
        batch = unique[start : start + _WATERMARK_QUERY_CHUNK]
        placeholders = ",".join("?" for _ in batch)
        rows = (
            _shared_db()
            .execute(
                f"SELECT message_id FROM persisted_message_ids "
                f"WHERE session_id = ? AND message_id IN ({placeholders})",
                [session_id, *batch],
            )
            .fetchall()
        )
        found.update(str(row[0]) for row in rows)
    return found


def mark_message_ids_persisted(session_id: str, message_ids: Sequence[str]) -> int:
    """Tombstone the given message ids; returns the number of newly inserted rows.

    Idempotent by primary key: re-marking an already-persisted id inserts
    nothing and reports 0.
    """
    unique = list(dict.fromkeys(mid for mid in message_ids if mid))
    if not unique:
        return 0
    created = datetime.now().strftime("%Y%m%d%H%M%S")
    cursor = _shared_db().executemany(
        "INSERT OR IGNORE INTO persisted_message_ids (session_id, message_id, created_at) "
        "VALUES (?, ?, ?)",
        [(session_id, mid, created) for mid in unique],
    )
    _shared_db().commit()
    return cursor.rowcount


def create_compaction_checkpoint(
    session_id: str,
    pre_compaction_turn: int,
    post_compaction_turn: int,
    summary_text: str = "",
) -> int:
    """Record a checkpoint after a successful compaction."""
    seq_row = (
        _shared_db()
        .execute(
            "SELECT COALESCE(MAX(checkpoint_seq), -1) + 1 FROM compaction_checkpoints "
            "WHERE session_id = ?",
            (session_id,),
        )
        .fetchone()
    )
    seq = seq_row[0]
    created = datetime.now().strftime("%Y%m%d%H%M%S")
    cursor = _shared_db().execute(
        "INSERT INTO compaction_checkpoints (session_id, checkpoint_seq, "
        "pre_compaction_turn, post_compaction_turn, summary_text, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, seq, pre_compaction_turn, post_compaction_turn, summary_text, created),
    )
    return int(cursor.lastrowid or 0)


def get_compaction_checkpoint(session_id: str, checkpoint_id: int) -> dict | None:
    row = (
        _shared_db()
        .execute(
            "SELECT * FROM compaction_checkpoints WHERE session_id = ? AND id = ?",
            (session_id, checkpoint_id),
        )
        .fetchone()
    )
    return dict(row) if row else None


def mark_messages_compacted(
    session_id: str,
    up_to_turn: int | None = None,
    from_turn: int | None = None,
    checkpoint_id: int | None = None,
) -> int:
    """Soft-delete messages by turn range (kept on disk, excluded from context)."""
    sql = "UPDATE messages SET compacted = 1, compaction_checkpoint_id = ? WHERE session_id = ?"
    params: list[Any] = [checkpoint_id, session_id]
    if up_to_turn is not None:
        sql += " AND turn_num <= ?"
        params.append(up_to_turn)
    if from_turn is not None:
        sql += " AND turn_num >= ?"
        params.append(from_turn)
    cursor = _shared_db().execute(sql, params)
    return cursor.rowcount


def unmark_messages_compacted(session_id: str, up_to_turn: int) -> int:
    cursor = _shared_db().execute(
        "UPDATE messages SET compacted = 0, compaction_checkpoint_id = NULL "
        "WHERE session_id = ? AND turn_num <= ?",
        (session_id, up_to_turn),
    )
    return cursor.rowcount


def restore_compaction_checkpoint(session_id: str, checkpoint_id: int) -> dict:
    """Restore the context to a checkpoint: compact everything after it, unmark
    everything up to it. Returns the checkpoint for the caller."""
    checkpoint = get_compaction_checkpoint(session_id, checkpoint_id)
    if checkpoint is None:
        raise ValueError(f"checkpoint not found: {checkpoint_id}")
    _shared_db().execute(
        "UPDATE messages SET compacted = 1, compaction_checkpoint_id = ? "
        "WHERE session_id = ? AND turn_num > ?",
        (checkpoint_id, session_id, checkpoint["pre_compaction_turn"]),
    )
    unmark_messages_compacted(session_id, up_to_turn=checkpoint["pre_compaction_turn"])
    return checkpoint


def _decode_json_columns(row: dict) -> dict:
    """Decode a message row's JSON-encoded cells in place and return it.

    Shared by :func:`get_turns_by_turn_num_scope` and
    :func:`get_history_by_turn_page`: decodes the ``content``/``tool_calls``/
    ``images``/``audios``/``videos`` columns back into Python objects and pops
    the internal ordering column ``ts_ms``.
    """
    # Internal columns — not part of the client-facing shape.
    row.pop("ts_ms", None)
    row.pop("idempotency_key", None)
    # ``strict=True`` keeps the previous behavior of letting malformed JSON
    # propagate instead of silently returning the raw cell.
    row["content"] = decode_content(row["content"], strict=True)
    row["tool_calls"] = decode_content(row["tool_calls"], strict=True)
    row["images"] = decode_content(row["images"], strict=True)
    row["audios"] = decode_content(row["audios"], strict=True)
    row["videos"] = decode_content(row["videos"], strict=True)
    return row


def get_turns_by_turn_num_scope(
    session_id: str,
    target_turn_num: int,
    half_scope: int = 5,
    only_eligible: bool = True,
    include_compacted: bool = False,
) -> list[dict]:
    """Fetch messages whose turn_num falls within a range centered on a target turn.

    Args:
        session_id: The session to query.
        target_turn_num: The central turn number.
        half_scope: How many turns to include on each side of the target (default: 5).

    Returns:
        A list of message row dicts, newest turn first, with JSON columns decoded.
    """
    with _shared_db():
        max_turn_num: int = get_max_turn_num(session_id)
        min_turn_num: int = 1

        # Return empty when the session has no messages at all.
        if max_turn_num == 0:
            return []

        # Clamp the requested window to the actual data range.
        max_turn_num = min(max_turn_num, target_turn_num + half_scope)
        min_turn_num = max(min_turn_num, target_turn_num - half_scope)

        rows = _message_repository.fetch_turn_range(
            session_id,
            min_turn_num,
            max_turn_num,
            only_eligible=only_eligible,
            include_compacted=include_compacted,
        )

        if rows is None or len(rows) == 0:
            return []

        # Decode JSON-encoded content and tool_calls back into Python objects.
        result: list[dict] = [_decode_json_columns(dict(row)) for row in rows]

        return result


@validate_call
def get_history_by_turn_page(
    session_id: str,
    min_turn_num: Annotated[int, Field(ge=1)] = 1,
    turn_page_size: Annotated[int, Field(ge=1)] = 10,
    turn_page_num: Annotated[int, Field(ge=1)] = 1,
    only_eligible: bool = True,
    include_compacted: bool = False,
) -> list[dict]:
    """Fetch a page of message history, paginated by turn number.

    Pages are ordered from newest to oldest: page 1 covers the most recent
    turn_page_size turns. A lower bound can be given via min_turn_num so the
    page never dips below it.

    Args:
        session_id: The session to query.
        min_turn_num: Inclusive lower bound for turn_num (>= 1).
        turn_page_size: Turns per page (>= 1).
        turn_page_num: 1-based page index from the newest turn backward.

    Returns:
        A list of message row dicts, newest turn first, with JSON columns decoded.
    """
    with _shared_db():
        max_turn_num: int = get_max_turn_num(session_id)

        # Short circuit when there is no history for this session.
        if max_turn_num == 0:
            return []

        # Compute the turn window for the requested page.
        target_end_turn_num: int = max_turn_num - (turn_page_num - 1) * turn_page_size

        target_start_turn_num: int = target_end_turn_num - turn_page_size + 1

        # Never page below the requested lower bound.
        if target_start_turn_num < min_turn_num:
            target_start_turn_num = min_turn_num

        rows = _message_repository.fetch_turn_range(
            session_id,
            target_start_turn_num,
            target_end_turn_num,
            only_eligible=only_eligible,
            include_compacted=include_compacted,
        )

        if rows is None or len(rows) == 0:
            return []

        # Decode JSON-encoded content and tool_calls back into Python objects.
        result: list[dict] = [_decode_json_columns(dict(row)) for row in rows]

        return result


def get_messages_by_lastest_n_turns(
    session_id: str, last_n: int = 5, only_eligible: bool = True
) -> list[dict]:
    """Convenience wrapper: fetch the last `last_n` turns of history.

    Delegates to paginated history with page 1 and the desired page size.
    """
    return get_history_by_turn_page(
        session_id,
        min_turn_num=1,
        turn_page_size=last_n,
        turn_page_num=1,
        only_eligible=only_eligible,
    )


def get_latest_user_message(session_id: str) -> dict | None:
    """The session's latest human-authored message row, or None."""
    row = _message_repository.latest_user_message(session_id)
    return _decode_json_columns(row) if row is not None else None


def session_has_messages(session_id: str) -> bool:
    """Whether the session has any persisted message row (cheap existence probe).

    Used by the stream-resume handler to distinguish "the turn ended while the
    client was away" (rows exist -> the client refetches) from "there is nothing
    to resume" (a deleted or never-used session).
    """
    with _shared_db():
        row = (
            _shared_db()
            .execute("SELECT 1 FROM messages WHERE session_id = ? LIMIT 1", (session_id,))
            .fetchone()
        )
    return row is not None


def find_user_turn_cut(
    session_id: str, turn_num: int, row_id: int | None = None
) -> tuple[int, int] | None:
    """Locate the user message a message edit starts from.

    Returns ``(ordinal, cut_turn_num)`` where ``ordinal`` is the 1-based count of
    USER human rows up to and including the edited one — the same counting rule
    ``agent.state_port.truncate_messages_after_turn`` applies to the checkpoint —
    and ``cut_turn_num`` is the persisted turn the edit deletes from.

    ``row_id`` (the clicked row) is authoritative; without it the newest user row
    at or before ``turn_num`` is used, which keeps an older client working.
    ``None`` = the turn has no user row anymore (already compacted away / never
    existed).
    """
    with _shared_db():
        row = None
        if row_id is not None:
            candidate = (
                _shared_db()
                .execute(
                    "SELECT id, turn_num, origin FROM messages WHERE session_id = ? AND id = ?",
                    (session_id, row_id),
                )
                .fetchone()
            )
            if candidate is not None and candidate[2] in (None, "user"):
                row = candidate
        if row is None:
            row = (
                _shared_db()
                .execute(
                    "SELECT id, turn_num FROM messages WHERE session_id = ? AND role = 'human' "
                    "AND (origin IS NULL OR origin = 'user') AND turn_num <= ? "
                    "ORDER BY turn_num DESC, id DESC LIMIT 1",
                    (session_id, turn_num),
                )
                .fetchone()
            )
        if row is None:
            return None
        ordinal = (
            _shared_db()
            .execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ? AND role = 'human' "
                "AND (origin IS NULL OR origin = 'user') "
                "AND (turn_num < ? OR (turn_num = ? AND id <= ?))",
                (session_id, row[1], row[1], row[0]),
            )
            .fetchone()[0]
        )
    return int(ordinal), int(row[1])


def delete_messages_from_turn(session_id: str, from_turn_num: int) -> int:
    """Hard-delete ``turn_num >= from_turn_num`` rows and re-point the tree leaf.

    Unlike :func:`mark_messages_compacted` (a soft delete: rows linger and
    ``get_max_turn_num`` still counts them) this DELETEs them, so the re-run's
    batch reuses ``from_turn_num`` as its turn number — the edited turn keeps its
    place in the transcript.

    ``session_leafs`` is reset to the newest surviving message (the turn before
    the cut) so the tree chain of the re-run appends there instead of pointing at
    a deleted row. Editing the FIRST turn clears the leaf: the session is back to
    its initial state.

    The persistence watermark is deliberately untouched: it tombstones graph
    message ids, and the deleted rows' ids never reappear (the checkpoint rows
    were removed with them by ``RemoveMessage``).

    Args:
        session_id: Session whose tail turns are removed.
        from_turn_num: First turn to delete (inclusive).

    Returns:
        The number of rows deleted.
    """
    with _shared_db():
        cur = _shared_db().execute(
            "DELETE FROM messages WHERE session_id = ? AND turn_num >= ?",
            (session_id, from_turn_num),
        )
        deleted = cur.rowcount
        previous = (
            _shared_db()
            .execute(
                "SELECT id FROM messages WHERE session_id = ? AND turn_num < ? "
                "ORDER BY turn_num DESC, id DESC LIMIT 1",
                (session_id, from_turn_num),
            )
            .fetchone()
        )
        if previous is not None:
            set_session_leaf(session_id, int(previous[0]))
        else:
            _shared_db().execute("DELETE FROM session_leafs WHERE session_id = ?", (session_id,))
    return deleted


def delete_messages_by_session(session_id: str) -> int:
    """Delete every session-scoped MesMemory row for *session_id*.

    Removes the message rows (the FTS5 triggers on ``messages`` purge both FTS
    indexes automatically) plus all derived session-scoped state: the
    ``persisted_message_ids`` watermark, message embeddings, the session leaf,
    compaction checkpoints, compression locks, context epochs and events. A
    deleted subagent or user session must not leave dangling persistence
    metadata behind, and a reused session id must start clean.

    Args:
        session_id: The session whose rows should be removed.

    Returns:
        The number of message rows deleted.
    """
    db = _shared_db()
    with db:
        for table in (
            "message_embeddings",
            "session_leafs",
            "compaction_checkpoints",
            "compression_locks",
            "context_epoch",
            "events",
            "persisted_message_ids",
        ):
            db.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
        cur = db.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
    return cur.rowcount


def _decode_title_content(raw_content: str | None) -> str:
    """Decode a stored content cell into plain text suitable as a session title.

    Stored content is ``json.dumps(...)`` — a JSON-encoded string. It may be a
    plain text string, or a multimodal structured array like
    ``[{"type":"text","text":"..."},{"type":"image",...}]``. This extractor
    returns the first text segment (trimmed), or a fallback when nothing usable.
    """
    decoded = decode_content(raw_content) if raw_content else None
    if isinstance(decoded, str):
        return decoded.strip()
    if isinstance(decoded, list):
        for part in decoded:
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ):
                return part["text"].strip()
    return ""


def get_session_ids() -> list[dict]:
    """Enumerate all distinct top-level sessions from the messages table.

    Returns one row per session, ordered by most recent activity first:

        [{
            "session_id":   str,
            "created_time": str,   # oldest message timestamp = true session creation (YYYYMMDDHHmmss)
            "last_time":    str,   # newest message timestamp = last activity (YYYYMMDDHHmmss)
            "title":        str,   # derived from the latest human message; "" when no usable text
        }, ...]

    Subagent sessions (keyed with an ``agent:<agent_id>:subagent:`` prefix
    hierarchy) are excluded in SQL, so only user-facing conversations are
    listed. The title subquery and the aggregation run as one statement.

    There is no separate sessions table: a session's lifetime is derived from
    its message rows. ``created_time`` is therefore ``MIN(timestamp)`` (the
    first message of the session) and ``last_time`` is ``MAX(timestamp)``
    (the latest activity). Both use the same ``YYYYMMDDHHmmss`` format. The
    client renders ``created_time`` as the "Created" label and keeps
    ``last_time`` for activity sorting/display, so renaming a session long
    after it started no longer rewrites its creation time.
    """
    with _shared_db():
        rows = (
            _shared_db()
            .execute("""
            SELECT
                agg.session_id,
                agg.created_time,
                agg.last_time,
                (
                    SELECT m2.content
                    FROM messages m2
                    WHERE m2.session_id = agg.session_id
                      AND m2.role = 'human'
                      AND (m2.origin IS NULL OR m2.origin = 'user')
                    ORDER BY m2.turn_num DESC, m2.id DESC
                    LIMIT 1
                ) AS title_content
            FROM (
                SELECT session_id,
                       MIN(timestamp) AS created_time,
                       MAX(timestamp) AS last_time,
                       MAX(ts_ms) AS last_sort
                FROM messages
                WHERE instr(session_id, ':subagent:') = 0
                GROUP BY session_id
            ) agg
            ORDER BY agg.last_sort DESC, agg.last_time DESC
        """)
            .fetchall()
        )

    result: list[dict] = []
    for row in rows:
        # Title comes from the latest human message of the session (the
        # user's most recent question). Only user-origin human rows qualify
        # (``origin`` NULL = legacy rows written before origin tagging, or
        # ``'user'`` for current entries); background subagent-completion
        # carriers (``origin = 'subagent_completion'``) and other internal
        # injections (task_intent / cron) are excluded, so a carrier never
        # becomes the session title. A session whose only human rows are
        # internal gets an empty title, which the client renders as an i18n
        # placeholder (e.g. New chat, "New chat") instead of leaking the raw session_id.
        result.append(
            {
                "session_id": str(row["session_id"]),
                "created_time": str(row["created_time"]),
                "last_time": str(row["last_time"]),
                "title": _decode_title_content(row["title_content"]),
            }
        )
    return result
