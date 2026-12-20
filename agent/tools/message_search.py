#!/usr/bin/env python3
import re
import json
import asyncio
import sqlite3
from loguru import logger
import concurrent.futures
from config import SRC_DIR
from config.features import TOOLS_TIMEOUTS
from pub.func import extract_text_from_content, rand_str_to_int, run_async
from typing import Annotated, Any, cast

from agent.tools.pub_base.tool_utils import tool_error as _tool_error
from models import build_main_llm
from langchain.tools import BaseTool, tool
from pydantic import BaseModel, Field
from langgraph.prebuilt.tool_node import InjectedState
from context_engine import get_db, search_messages, get_turns_by_turn_num_scope
from context_engine.store.db import ConnectionLike

# Bound to the feature registry (single source of truth); name preserved.
MAX_SESSION_CHARS = TOOLS_TIMEOUTS["message_search_max_session_chars"]

# Checkpoint fallback bounds (two-stage query): the newest checkpoint is
# scanned newest-first, capped by message count and by MAX_SESSION_CHARS
# accumulated characters; the hit cap aligns with the FTS path's 50 matches.
_FTS_MATCH_LIMIT = 50
_CHECKPOINT_SCAN_MAX_MESSAGES = 200
_CHECKPOINT_SNIPPET_CHARS = 600


class MessageSearchSchema(BaseModel):
    query: str | None = Field(
        default=None,
        description="Search query — keywords, phrases, or boolean expressions to find in past sessions. Omit this parameter entirely to browse recent sessions instead (returns titles, previews, timestamps with no LLM cost).",
    )
    role_filter: str | None = Field(
        default=None,
        description="Optional: only search messages from specific roles (comma-separated). E.g. 'user,assistant' to skip tool outputs.",
    )
    limit: int = Field(default=3, description="Max sessions to summarize (default: 3, max: 5).")
    semantic: bool = Field(
        default=False,
        description="Semantic mode: rank past messages by embedding similarity to the "
        "query instead of FTS keyword matching.",
    )
    cross_session: bool = Field(
        default=False,
        description="Search across ALL other sessions instead of just the current one. "
        "Default False searches the current session (including compacted messages). "
        "Set to True when looking for work done in a different session.",
    )


class ConversationTruncator:
    """Format a session transcript and pick the character window that
    maximises coverage of the query matches."""

    @staticmethod
    def format_conversation(messages: list[dict[str, Any]]) -> str:
        """Format session messages into a readable transcript for summarization."""
        parts = []
        for msg in messages:
            role = msg.get("role", "unknown").upper()
            content = msg.get("content") or ""
            tool_name = msg.get("tool_name")

            if role == "TOOL" and tool_name:
                # Truncate long tool outputs
                if len(content) > 500:
                    content = content[:250] + "\n...[truncated]...\n" + content[-250:]
                parts.append(f"[TOOL:{tool_name}]: {content}")
            elif role == "AI":
                # Include tool call names if present
                tool_calls = msg.get("tool_calls")
                if tool_calls and isinstance(tool_calls, list):
                    tc_names = []
                    for tc in tool_calls:
                        if isinstance(tc, dict):
                            name = tc.get("name") or tc.get("function", {}).get("name", "?")
                            tc_names.append(name)
                    if tc_names:
                        parts.append(f"[ASSISTANT]: [Called: {', '.join(tc_names)}]")
                    if content:
                        parts.append(f"[ASSISTANT]: {content}")
                else:
                    parts.append(f"[ASSISTANT]: {content}")
            else:
                parts.append(f"[{role}]: {content}")

        return "\n\n".join(parts)

    @staticmethod
    def truncate_around_matches(
        full_text: str, query: str, max_chars: int = MAX_SESSION_CHARS
    ) -> str:
        """
        Truncate a conversation transcript to *max_chars*, choosing a window
        that maximises coverage of positions where the *query* actually appears.

        Strategy (in priority order):
        1. Try to find the full query as a phrase (case-insensitive).
        2. If no phrase hit, look for positions where all query terms appear
           within a 200-char proximity window (co-occurrence).
        3. Fall back to individual term positions.

        Once candidate positions are collected the function picks the window
        start that covers the most of them.
        """
        if len(full_text) <= max_chars:
            return full_text

        text_lower = full_text.lower()
        query_lower = query.lower().strip()
        match_positions: list[int] = []

        # --- 1. Full-phrase search ------------------------------------------------
        phrase_pat = re.compile(re.escape(query_lower))
        match_positions = [m.start() for m in phrase_pat.finditer(text_lower)]

        # --- 2. Proximity co-occurrence of all terms (within 200 chars) -----------
        if not match_positions:
            terms = query_lower.split()
            if len(terms) > 1:
                # Collect every occurrence of each term
                term_positions: dict[str, list[int]] = {}
                for t in terms:
                    term_positions[t] = [m.start() for m in re.finditer(re.escape(t), text_lower)]
                # Slide through positions of the rarest term and check proximity
                rarest = min(terms, key=lambda t: len(term_positions.get(t, [])))
                for pos in term_positions.get(rarest, []):
                    if all(
                        any(abs(p - pos) < 200 for p in term_positions.get(t, []))
                        for t in terms
                        if t != rarest
                    ):
                        match_positions.append(pos)

        # --- 3. Individual term positions (last resort) ---------------------------
        if not match_positions:
            terms = query_lower.split()
            for t in terms:
                for m in re.finditer(re.escape(t), text_lower):
                    match_positions.append(m.start())

        if not match_positions:
            # Nothing at all — take from the start
            truncated = full_text[:max_chars]
            suffix = (
                "\n\n...[later conversation truncated]..." if max_chars < len(full_text) else ""
            )
            return truncated + suffix

        # --- Pick window that covers the most match positions ---------------------
        match_positions.sort()

        best_start = 0
        best_count = 0
        for candidate in match_positions:
            ws = max(0, candidate - max_chars // 4)  # bias: 25% before, 75% after
            we = ws + max_chars
            if we > len(full_text):
                ws = max(0, len(full_text) - max_chars)
                we = len(full_text)
            count = sum(1 for p in match_positions if ws <= p < we)
            if count > best_count:
                best_count = count
                best_start = ws

        start = best_start
        end = min(len(full_text), start + max_chars)

        truncated = full_text[start:end]
        prefix = "...[earlier conversation truncated]...\n\n" if start > 0 else ""
        suffix = "\n\n...[later conversation truncated]..." if end < len(full_text) else ""
        return prefix + truncated + suffix


class SessionSearcher:
    """FTS5 search over messages plus retrieval of each match's conversation scope.

    The default scope is the current session; ``cross_session=True`` searches
    every other session instead.
    """

    def search(
        self,
        query: str,
        session_id: str,
        role_filter: str | None,
        cross_session: bool = False,
    ) -> list[dict[str, Any]]:
        """FTS5 search — get matches ranked by relevance."""
        role_list = None
        if role_filter and role_filter.strip():
            role_list = [r.strip() for r in role_filter.split(",") if r.strip()]

        return search_messages(
            query=query,
            session_id=session_id,
            role_filter=role_list,
            limit=_FTS_MATCH_LIMIT,  # Get more matches to find unique sessions
            offset=0,
            cross_session=cross_session,
        )

    def collect_tasks(
        self, query: str, session_id: str, raw_results: list[dict[str, Any]]
    ) -> list[tuple[str, dict[str, Any], str]]:
        """Format + truncate each match's conversation scope into a summary task."""
        # context of message
        raw_scopes: list[list[dict[str, Any]]] = []
        for result in raw_results:
            raw_scopes.append(get_turns_by_turn_num_scope(result["session_id"], result["turn_num"]))

        tasks: list[tuple[str, dict[str, Any], str]] = []
        for messages, match_info in zip(raw_scopes, raw_results):
            try:
                if not messages:
                    continue
                conversation_text = _format_conversation(messages)
                conversation_text = _truncate_around_matches(conversation_text, query)
                # Attribute the task to the session that actually contained the
                # hit. In cross-session mode that is NOT the caller's session.
                tasks.append((match_info["session_id"], match_info, conversation_text))
            except Exception as e:
                logger.warning(
                    "Failed to prepare session %s: %s",
                    session_id,
                    e,
                    exc_info=True,
                )
        return tasks


class SessionSummarizer:
    """Parallel LLM summarization of prepared conversation transcripts."""

    @staticmethod
    async def summarize(conversation_text: str, query: str) -> str | None:
        """Summarize a single session conversation focused on the search query."""
        system_prompt = (
            "You are reviewing a past conversation transcript to help recall what happened. "
            "Summarize the conversation with a focus on the search topic. Include:\n"
            "1. What the user asked about or wanted to accomplish\n"
            "2. What actions were taken and what the outcomes were\n"
            "3. Key decisions, solutions found, or conclusions reached\n"
            "4. Any specific commands, files, URLs, or technical details that were important\n"
            "5. Anything left unresolved or notable\n\n"
            "Be thorough but concise. Preserve specific details (commands, paths, error messages) "
            "that would be useful to recall. Write in past tense as a factual recap."
        )

        user_prompt = (
            f"Search topic: {query}\n"
            f"CONVERSATION TRANSCRIPT:\n{conversation_text}\n\n"
            f"Summarize this conversation with focus on: {query}"
        )

        try:
            main_llm = build_main_llm()
        except RuntimeError:
            logger.warning("No auxiliary model available for session summarization")
            return None

        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = main_llm.invoke(
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ]
                )

                content = response.content

                if content:
                    # The summarizer prompt asks for plain prose; a provider that
                    # frames the answer as content blocks still lands as text in
                    # the JSON summary payload (langchain's ``content`` union is
                    # the third-party boundary this cast names).
                    return cast("str", content)
                # Reasoning-only / empty — let the retry loop handle it
                logger.warning(
                    "Session search LLM returned empty content (attempt %d/%d)",
                    attempt + 1,
                    max_retries,
                )
                if attempt < max_retries - 1:
                    await asyncio.sleep(1 * (attempt + 1))
                    continue
                return content if isinstance(content, str) else None
            except RuntimeError:
                logger.warning("No auxiliary model available for session summarization")
                return None
            except Exception as e:
                if attempt < max_retries - 1:
                    await asyncio.sleep(1 * (attempt + 1))
                else:
                    logger.warning(
                        "Session summarization failed after %d attempts: %s",
                        max_retries,
                        e,
                        exc_info=True,
                    )
                    return None

    def summarize_all(
        self, tasks: list[tuple[str, dict[str, Any], str]], query: str
    ) -> list[str | None | BaseException]:
        """Summarize all sessions with bounded concurrency (sync: bridges internally).

        Not ``async`` on purpose — the body awaits nothing itself, it hands the
        coroutine batch to ``run_async``. Declaring it async made the single
        caller receive an un-awaited coroutine, which ``collect_summaries`` then
        failed to iterate ("'coroutine' object is not iterable"), so every
        session search returned an error instead of summaries.
        """

        async def _summarize_all() -> list[str | None | BaseException]:
            max_concurrency = 5
            semaphore = asyncio.Semaphore(max_concurrency)

            async def _bounded_summary(text: str) -> str | None:
                async with semaphore:
                    return await _summarize(text, query)

            coros = [_bounded_summary(text) for _, _, text in tasks]
            return await asyncio.gather(*coros, return_exceptions=True)

        # Use _run_async() which properly manages event loops across
        # CLI, gateway, and worker-thread contexts.  The previous
        # pattern (asyncio.run() in a ThreadPoolExecutor) created a
        # disposable event loop that conflicted with cached
        # AsyncOpenAI/httpx clients bound to a different loop,
        # causing deadlocks in gateway mode (#2681).
        return run_async(_summarize_all())

    @staticmethod
    def collect_summaries(
        tasks: list[tuple[str, dict[str, Any], str]],
        results: list[str | None | BaseException],
    ) -> list[str]:
        """Assemble per-session summaries; failed/missing ones fall back to a
        raw preview so matched sessions aren't silently dropped (fixes #3409)."""
        summaries: list[str] = []
        for (session_id, match_info, conversation_text), result in zip(tasks, results):
            if isinstance(result, BaseException):
                logger.warning(
                    "Failed to summarize session %s: %s",
                    session_id,
                    result,
                    exc_info=True,
                )
                result = None

            # Prefer resolved parent session metadata over FTS5 match metadata.
            # match_info carries source/model from the *child* session that contained
            # the FTS5 hit; after _resolve_to_parent() the session_id points to the
            # session the user actually cares about (#15909).
            if result:
                summary = result
            else:
                # Fallback: raw preview so matched sessions aren't silently
                # dropped when the summarizer is unavailable (fixes #3409).
                preview = (
                    (conversation_text[:500] + "\n…[truncated]")
                    if conversation_text
                    else "No preview available."
                )
                summary = f"[Raw preview — summarization unavailable]\n{preview}"

            summaries.append(summary)
        return summaries


def _format_conversation(messages: list[dict[str, Any]]) -> str:
    return ConversationTruncator.format_conversation(messages)


def _truncate_around_matches(full_text: str, query: str, max_chars: int = MAX_SESSION_CHARS) -> str:
    return ConversationTruncator.truncate_around_matches(full_text, query, max_chars)


async def _summarize(conversation_text: str, query: str) -> str | None:
    return await SessionSummarizer.summarize(conversation_text, query)


def _recent_sessions(db: ConnectionLike, session_id: str, limit: int) -> str:
    """Return metadata for the most recent sessions (no LLM cost)."""
    try:
        rows = db.execute(
            """
            SELECT session_id,
                   MIN(CASE WHEN role = 'human' AND (origin IS NULL OR origin = 'user')
                            THEN content END) AS first_user_msg,
                   MAX(timestamp) AS last_activity
            FROM messages
            WHERE session_id != ?
            GROUP BY session_id
            ORDER BY last_activity DESC
            LIMIT ?
            """,
            (session_id, limit),
        ).fetchall()

        results = []
        for row in rows:
            sid = row["session_id"]
            preview = row["first_user_msg"] or ""
            if isinstance(preview, list):
                preview = next(
                    (
                        p.get("text", "")
                        for p in preview
                        if isinstance(p, dict) and p.get("type") == "text"
                    ),
                    "[multimodal content]",
                )
            preview = (preview[:200] + "…") if len(preview) > 200 else preview
            results.append(
                {
                    "session_id": sid,
                    "preview": preview,
                    "last_activity": row["last_activity"],
                }
            )

        return json.dumps(
            {
                "success": True,
                "query": None,
                "mode": "recent_sessions",
                "results": results,
                "count": len(results),
            },
            ensure_ascii=False,
        )
    except Exception as e:
        logger.exception("Recent sessions query failed: %s", e, exc_info=True)
        return _tool_error(f"Recent sessions query failed: {str(e)}", success=False)


# ── Checkpoint fallback (two-stage query) ────────────────────────────────
# A turn is written to the messages table only when it ends, so the running
# turn is invisible to FTS. When the messages table has no match, fall back to
# the session's newest checkpoint and keyword-match state["messages"].

_FTS_OPERATORS = frozenset({"AND", "OR", "NOT"})
_CHECKPOINT_ROLE_TYPES: dict[str, str] = {
    "human": "human",
    "user": "human",
    "ai": "ai",
    "assistant": "ai",
    "tool": "tool",
}


def _checkpoint_db_available() -> bool:
    """True when the checkpoint SQLite file exists."""
    return (SRC_DIR / "checkpoints" / "sqlite.db").exists()


def _checkpoint_thread_has_state(session_id: str) -> bool:
    """True when the checkpoint DB holds at least one checkpoint for *session_id*.

    Read-only probe: a thread that never checkpointed cannot yield fallback
    hits, and skipping it avoids building the agent for nothing.
    """
    db_file = SRC_DIR / "checkpoints" / "sqlite.db"
    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=1.0)
        try:
            row = conn.execute(
                "SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1",
                (rand_str_to_int(session_id),),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return row is not None


def _checkpoint_message_types(role_filter: str | None) -> set[str] | None:
    """Map an FTS-style role_filter onto LangChain message types.

    ``None``/blank means no filtering. Unknown role names match nothing,
    mirroring the FTS path's ``role IN (...)`` semantics.
    """
    if not role_filter or not role_filter.strip():
        return None
    return {
        _CHECKPOINT_ROLE_TYPES[role.strip().lower()]
        for role in role_filter.split(",")
        if role.strip() and role.strip().lower() in _CHECKPOINT_ROLE_TYPES
    }


def _text_matches_query(text: str, query: str) -> bool:
    """Case-insensitive phrase match first, then any non-operator term."""
    if not text:
        return False
    haystack = text.lower()
    needle = query.lower().strip()
    if not needle:
        return False
    if needle in haystack:
        return True
    return any(
        term.strip('"*') in haystack
        for term in needle.split()
        if term.upper() not in _FTS_OPERATORS and term.strip('"*')
    )


def _search_latest_checkpoint_messages(
    query: str, session_id: str, role_filter: str | None, limit: int
) -> list[dict[str, Any]]:
    """Fallback search over the newest checkpoint state of *session_id*.

    ``aclean_old_checkpoints()`` keeps only the newest checkpoint per thread,
    so ``aget_state()`` yields the full accumulated transcript without
    replaying writes. Messages are scanned newest-first; hit dicts carry the
    same fields as FTS matches and are tagged ``source="checkpoint"`` so the
    model knows they may include not-yet-persisted turns. Scanning stops at
    `_CHECKPOINT_SCAN_MAX_MESSAGES` messages or `MAX_SESSION_CHARS`
    accumulated characters, whichever comes first.
    """
    if not TOOLS_TIMEOUTS["message_search_checkpoint_fallback_enabled"]:
        return []
    if not _checkpoint_db_available() or not _checkpoint_thread_has_state(session_id):
        return []

    allowed_types = _checkpoint_message_types(role_filter)
    if allowed_types is not None and not allowed_types:
        return []

    async def _load_checkpoint_state() -> Any:
        from agent.core import agent_lease
        from pub.func import build_agent_config

        async with agent_lease() as agent:
            return await agent.aget_state(config=build_agent_config(session_id))

    state = run_async(_load_checkpoint_state())
    values = getattr(state, "values", None) or {}
    messages = list(values.get("messages", [])) if isinstance(values, dict) else []

    hits: list[dict[str, Any]] = []
    scanned_chars = 0
    total = len(messages)
    for offset, msg in enumerate(reversed(messages)):
        if offset >= _CHECKPOINT_SCAN_MAX_MESSAGES or scanned_chars >= MAX_SESSION_CHARS:
            break
        if len(hits) >= limit:
            break

        msg_type = str(getattr(msg, "type", "") or "")
        if allowed_types is not None and msg_type not in allowed_types:
            continue

        content = getattr(msg, "content", "")
        text = extract_text_from_content(content) or (str(content) if content is not None else "")
        scanned_chars += len(text)
        if not _text_matches_query(text, query):
            continue

        tool_name = getattr(msg, "name", None) if msg_type == "tool" else None
        formatted = _format_conversation(
            [
                {
                    "role": msg_type,
                    "content": text,
                    "tool_name": tool_name,
                    "tool_calls": getattr(msg, "tool_calls", None),
                }
            ]
        )
        hits.append(
            {
                "id": None,
                "session_id": session_id,
                "turn_num": total - offset,
                "role": msg_type,
                "snippet": _truncate_around_matches(
                    formatted, query, max_chars=_CHECKPOINT_SNIPPET_CHARS
                ),
                "timestamp": None,
                "tool_name": tool_name,
                "context": [],
                "source": "checkpoint",
            }
        )
    return hits


def session_search(
    query: str | None,
    session_id: str,
    role_filter: str | None = None,
    limit: int = 3,
    cross_session: bool = False,
) -> str:
    """Search message history and return focused summaries of matching sessions.

    Uses FTS5 to find matches, then summarizes the top sessions with the
    configured auxiliary session_search model. By default the search is scoped
    to the current session (including compacted messages); with
    ``cross_session=True`` all other sessions are searched instead.
    """
    db: ConnectionLike = get_db()

    # Defensive: models (especially open-source) may send non-int limit values
    # (None when JSON null, string "int", or even a type object).  Coerce to a
    # safe integer before any arithmetic/comparison to prevent TypeError.
    if not isinstance(limit, int):
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 3
    limit = max(1, min(limit, 5))  # Clamp to [1, 5]

    # Recent sessions mode: when query is empty, return metadata for recent sessions.
    # No LLM calls — just DB queries for titles, previews, timestamps.
    if not query or not query.strip() or query.strip() == "":
        return _recent_sessions(db, session_id, limit)

    query = query.strip()

    try:
        searcher = SessionSearcher()
        raw_results = searcher.search(query, session_id, role_filter, cross_session)

        if not raw_results or len(raw_results) == 0:
            # The checkpoint fallback only knows how to load the caller's own
            # session, so it must not fire for a cross-session search.
            if not cross_session:
                try:
                    checkpoint_results = _search_latest_checkpoint_messages(
                        query, session_id, role_filter, _FTS_MATCH_LIMIT
                    )
                except Exception as e:
                    logger.warning(
                        "Checkpoint fallback search failed for session %s: %s",
                        session_id,
                        e,
                        exc_info=True,
                    )
                    checkpoint_results = []

                if checkpoint_results:
                    return json.dumps(
                        {
                            "success": True,
                            "query": query,
                            "source": "checkpoint",
                            "mode": "checkpoint_fallback",
                            "results": checkpoint_results,
                            "count": len(checkpoint_results),
                            "message": (
                                "No matches in persisted sessions; results come from the newest "
                                "session checkpoint and may include not-yet-persisted turns."
                            ),
                        },
                        ensure_ascii=False,
                    )

            return json.dumps(
                {
                    "success": True,
                    "query": query,
                    "results": [],
                    "count": 0,
                    "message": "No matching sessions found.",
                },
                ensure_ascii=False,
            )

        tasks = searcher.collect_tasks(query, session_id, raw_results)

        summarizer = SessionSummarizer()
        try:
            results = summarizer.summarize_all(tasks, query)
        except concurrent.futures.TimeoutError:
            logger.warning(
                "Session summarization timed out after 60 seconds",
                exc_info=True,
            )
            return json.dumps(
                {
                    "success": False,
                    "error": "Session summarization timed out. Try a more specific query or reduce the limit.",
                },
                ensure_ascii=False,
            )

        summaries = summarizer.collect_summaries(tasks, results)

        return json.dumps(
            {"success": True, "query": query, "results": summaries, "count": len(summaries)},
            ensure_ascii=False,
        )

    except Exception as e:
        logger.exception("Session search failed: %s", e, exc_info=True)
        return _tool_error(f"Search failed: {str(e)}", success=False)


def _run_semantic_search(
    query: str, session_id: str | None, limit: int, cross_session: bool = False
) -> str:
    """Embedding-similarity ranking over MesMemory messages."""
    from context_engine.embeddings import semantic_search

    # semantic_search treats session_id=None as "all sessions".
    search_sid = None if cross_session else session_id
    # run_async, not asyncio.run: the latter creates a disposable loop that
    # conflicts with the cached AsyncOpenAI/httpx clients bound to the gateway's
    # loop (the deadlock the sibling path above documents), while run_async
    # bridges sync→async across CLI, gateway and worker-thread callers.
    try:
        matches = run_async(semantic_search(query, search_sid, limit))
    except Exception as exc:  # noqa: BLE001 - optional semantic mode must not kill a turn
        logger.warning("message_search semantic mode unavailable: {}", exc)
        return (
            "Semantic search is currently unavailable "
            f"({type(exc).__name__}: {exc}). Use keyword search (semantic=False) instead."
        )
    if not matches:
        return (
            "No semantically similar messages found. The embedding index may "
            "still be empty — keyword search (semantic omitted) covers unindexed rows."
        )

    lines = ["Semantic matches (highest similarity first):"]
    for match in matches:
        content = match.get("content")
        if isinstance(content, (list, dict)):
            import json

            content = json.dumps(content, ensure_ascii=False)
        preview = str(content)[:300]
        lines.append(
            f"- [{match['score']}] ({match['session_id']} turn {match['turn_num']}, "
            f"{match['role']}) {preview}"
        )
    return "\n".join(lines)


@tool("message_search", args_schema=MessageSearchSchema)
def _message_search_tool(
    query: str | None = None,
    role_filter: str | None = None,
    limit: int = 3,
    semantic: bool = False,
    cross_session: bool = False,
    session_id: Annotated[str, InjectedState("session_id")] = "",
) -> str:
    """Search past conversations, or browse recent sessions. This is your recall tool.

    THREE MODES:
    1. Recent sessions (no query): Call with no arguments to see what was worked on recently.
       Returns titles, previews, and timestamps. Zero LLM cost, instant.
       Lists OTHER sessions (the current session is excluded).
    2. Same-session search (default, cross_session=False): Search the CURRENT session's
       message history, including messages that were compressed/compacted away (soft-deleted
       but still FTS-indexed). Use this to recall details lost to context compression.
    3. Cross-session search (cross_session=True): Search ALL OTHER sessions' messages.
       Use when the user references work done in a different session.
       Works with both keyword (semantic=False) and semantic (semantic=True) modes.

    USE THIS PROACTIVELY when:
    - The user says 'we did this before', 'remember when', 'last time', 'as I mentioned'
    - The user asks about a topic you worked on before but don't have in current context
    - The user references a project, person, or concept that seems familiar but isn't in memory
    - You want to check if you've solved a similar problem before
    - The user asks 'what did we do about X?' or 'how did we fix Y?'
    - The user says 'in another session' or 'last time we worked on this'

    Don't hesitate to search when it is actually cross-session -- it's fast and cheap.
    Better to search and confirm than to guess or ask the user to repeat themselves.

    Search syntax: keywords joined with OR for broad recall (elevenlabs OR baseten OR funding),
    phrases for exact match ("docker networking"), boolean (python NOT java), prefix (deploy*).
    IMPORTANT: Use OR between keywords for best results — FTS5 defaults to AND which misses
    sessions that only mention some terms. If a broad OR query returns nothing, try individual
    keyword searches in parallel. Returns summaries of the top matching sessions.
    When the messages table has no match, the search falls back to the session's newest
    checkpoint state (turns not yet persisted); such results carry source=checkpoint.
    """
    if semantic:
        if not query:
            return "Error: semantic search requires a query."
        return _run_semantic_search(query, session_id or None, limit, cross_session)

    return session_search(query, session_id, role_filter, limit, cross_session)


def build_message_search_tool() -> BaseTool:
    """Return the message search tool with error handling enabled."""
    _message_search_tool.handle_tool_error = True
    # Pure recall: replaying the same query adds no new information unless the
    # store changed. The guardrail can hash the result; an LLM summary that
    # varies naturally simply reads as progress.
    _message_search_tool.metadata = {
        "scope": "both",
        "concurrent_safe": True,
        "compactable": True,
        "prune_summary": "message search",
        "delegation_pressure": "count",
        "idempotent": True,
    }
    return _message_search_tool
