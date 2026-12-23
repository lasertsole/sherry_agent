"""Compression application: cutoff, non-LLM strategies, under-lock pipeline.

The two under-lock variants stay duplicated on purpose: the sync and async
paths have different cancel/await semantics, so collapsing them would change
behaviour. The multi-strategy pipeline belongs beside them.
"""

# allow: SIZE_OK — the bulk is the two under-lock application variants plus the
# multi-strategy pipeline that belongs beside them; splitting the pipeline from
# the application would scatter the compression contract.

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, cast

from langchain.agents.middleware import ModelRequest
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.typing import ContextT
from loguru import logger

from config.features import SUMMARIZATION
from pub.func.message.classify import is_user_message
from pub.func.message.target_truncation import target_truncate_tool_outputs
from pub.func.message.token_truncation import truncate_by_tokens
from pub.func.message.tool_args_truncate import truncate_tool_args
from pub.func.message.tool_output_prune import prune_tool_outputs
from pub.func.message.turn_utils import split_into_turns, split_turn
from runtime import StateKey, state_register_mem

from .compaction_lock import CompactionLock, CompactionLockError
from .media_offload import offload_inline_media
from .microcompact import maybe_local_microcompact
from .state_aliases import (
    _LAST_ASSISTANT_COMPLETED_KEY,
    _PREVIOUS_FILE_OPS_KEY,
    _SKIP_LLM_KEY,
)
from .thresholds import resolve_compression_threshold, resolve_truncate_threshold
from .summarization_components import MessageTruncator, OrphanPairRepairer, find_tool_name
from .summary_doc import SummaryDoc
from .summary_generation import (
    _SUMMARY_CLOSE_TAG,
    _SUMMARY_LC_SOURCE,
    _build_static_fallback_summary,
    _extract_file_operations,
    _filter_summary_messages,
    _format_file_ops,
    _labeled_file_ops,
)

# ZCode parity (Layer 3): restore the most recently touched files after a
# compaction. Budgets are in TOKENS (not chars) so a CJK session gets the same
# real budget as an English one — ``estimate_text_tokens`` is the shared meter.
_POST_COMPACT_MAX_FILES = 5
_POST_COMPACT_MAX_FILE_TOKENS = 5_000
_POST_COMPACT_MAX_TOTAL_TOKENS = 50_000
# FileLicense.source values that qualify as "recently read/written". ``note_edit``
# keeps the originating source, so an edited file still carries read/overwrite.
_RESTORE_SOURCE_TOOLS = frozenset({"read", "overwrite"})
# Tools whose tool_calls name a file path — used to recover candidates whose
# license was revoked by ``_invalidate_compressed_read_licenses``.
_RESTORE_FILE_TOOLS = frozenset({"read_file", "write_file", "patch_file"})
# Persona / instruction files are injected into the system prompt already;
# re-injecting their disk content post-compaction wastes the budget.
_RESTORE_EXCLUDED_BASENAMES = frozenset(
    {"MEMORY.md", "USER.md", "FACTS.md", "AGENTS.md", "SOUL.md", "ROLE.md"}
)
# Binary/media files have no text to restore (read_file uses a vision/PDF path).
_RESTORE_EXCLUDED_SUFFIXES = frozenset(
    {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}
)


def _restore_excluded_paths(session_id: str) -> set[str]:
    """Absolute paths that must not be re-injected (plan / persona files)."""
    excluded: set[str] = set()
    try:
        from config.path import WORKSPACE_DIR, session_plans_dir

        plans_dir = session_plans_dir(session_id)
        if plans_dir is not None:
            excluded.add(str(plans_dir.resolve()))
        # Persona files live under the workspace root (and its template seed).
        for root in (WORKSPACE_DIR, WORKSPACE_DIR / "template"):
            for name in _RESTORE_EXCLUDED_BASENAMES:
                excluded.add(str((root / name).resolve()))
    except Exception:  # noqa: BLE001, S110 — fail-open: exclusion is best-effort
        pass
    return excluded


def _is_excluded_restore_path(path: str, excluded: set[str], preserved: set[str]) -> bool:
    """True when *path* is a plan/persona file or is already in the preserved tail."""
    p = Path(path)
    if p.name in _RESTORE_EXCLUDED_BASENAMES:
        return True
    if p.suffix.lower() in _RESTORE_EXCLUDED_SUFFIXES:
        return True
    resolved = str(p.resolve())
    if resolved in excluded or resolved in preserved:
        return True
    # A path inside the session plan directory is excluded even if the file has
    # a different basename (e.g. task-*.json plans).
    return any(
        resolved == d or resolved.startswith(d + "/") for d in excluded if d.endswith("plans")
    )


def _preserved_file_paths(messages: Sequence[BaseMessage]) -> set[str]:
    """Resolve file paths already visible in the preserved tail of *messages*."""
    paths: set[str] = set()
    for message in messages:
        for tool_call in getattr(message, "tool_calls", None) or []:
            if tool_call.get("name") not in _RESTORE_FILE_TOOLS:
                continue
            for key in ("file_path", "path"):
                value = (tool_call.get("args") or {}).get(key)
                if isinstance(value, str) and value:
                    try:
                        paths.add(str(Path(value).resolve()))
                    except OSError:
                        paths.add(value)
    return paths


def _candidate_restore_paths(
    original_messages: Sequence[BaseMessage],
    session_id: str,
    root_sid: str,
) -> list[tuple[str, str]]:
    """Recent ``(path, encoding)`` pairs, newest first, from read_state + tool_calls.

    ``read_state`` is the single source of truth (ZCode's ReadFileState parity).
    ``original_messages`` is consulted ONLY as a recovery channel: compression
    revokes licenses for reads it summarizes away, so a file read before the cut
    may have no license left even though its content is exactly what Layer 3
    should restore. Paths are de-duplicated; read_state order wins. The codec
    rides along from the license so a UTF-16 file is decoded — and later
    licensed for write — in its own encoding, not silently turned into UTF-8.
    """
    from agent.tools.pub_base import recent_read_licenses

    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    for path, license_entry in recent_read_licenses(
        {root_sid, session_id}, sources=_RESTORE_SOURCE_TOOLS
    ):
        resolved = str(Path(path).resolve())
        if resolved not in seen:
            seen.add(resolved)
            candidates.append((resolved, license_entry.encoding or "utf-8"))
    # Recovery channel: walk the PRE-compact transcript so already-revoked reads
    # are not lost. Newer messages come later, so iterate in reverse.
    for message in reversed(original_messages):
        for tool_call in getattr(message, "tool_calls", None) or []:
            if tool_call.get("name") not in _RESTORE_FILE_TOOLS:
                continue
            for key in ("file_path", "path"):
                value = (tool_call.get("args") or {}).get(key)
                if not isinstance(value, str) or not value:
                    continue
                try:
                    resolved = str(Path(value).resolve())
                except OSError:
                    resolved = value
                if resolved not in seen:
                    seen.add(resolved)
                    candidates.append((resolved, "utf-8"))
    return candidates


_SUBAGENT_TASK_META_KEY = "subagent_task"


def _is_subagent_task_message(message: BaseMessage) -> bool:
    """True for the child's initial task HumanMessage (tagged at spawn)."""
    meta = getattr(message, "metadata", None) or {}
    return isinstance(meta, dict) and bool(meta.get(_SUBAGENT_TASK_META_KEY))


def _inject_subagent_task_anchor(
    final_messages: list[BaseMessage],
    original_messages: Sequence[BaseMessage],
) -> list[BaseMessage]:
    """Keep the child's task message visible after compression.

    The task no longer lives in the child's SystemMessage (it rides in the
    initial HumanMessage so chained steps can append like user turns), so a
    compaction that summarizes that message away would hide the requirements.
    Re-insert the tagged task message after the summary pair / before the
    preserved tail whenever it is no longer present. Non-child sessions carry
    no tagged message and are returned unchanged.
    """
    if any(_is_subagent_task_message(message) for message in final_messages):
        return final_messages
    anchor = next(
        (message for message in original_messages if _is_subagent_task_message(message)),
        None,
    )
    if anchor is None:
        return final_messages
    insert_at = 0
    for index, message in enumerate(final_messages):
        if getattr(message, "additional_kwargs", {}).get("lc_source") == _SUMMARY_LC_SOURCE:
            insert_at = index + 1
    return [*final_messages[:insert_at], anchor, *final_messages[insert_at:]]


#: Post-compaction notes hint budget (bytes), matching Codex's thread_hint.
_MAX_THREAD_HINT_BYTES = 4000
_NOTES_HINT_PREFIX = "[Notes thread hint — private model-only state, use silently]\n"
_NOTES_HINT_META_KEY = "notes_thread_hint"


def _truncate_utf8(text: str, limit: int) -> str:
    """Decode at most ``limit`` UTF-8 bytes without splitting a code point."""
    if limit <= 0:
        return ""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit].decode("utf-8", errors="ignore")


def _is_notes_hint_message(message: BaseMessage) -> bool:
    metadata = getattr(message, "metadata", None) or {}
    if isinstance(metadata, dict) and metadata.get(_NOTES_HINT_META_KEY):
        return True
    return str(getattr(message, "content", "")).startswith(_NOTES_HINT_PREFIX)


def _restore_notes_thread_hint(
    final_messages: list[BaseMessage],
    session_id: str,
) -> list[BaseMessage]:
    """Inject a notes-derived thread hint after compression (Codex parity).

    Reads the most recently modified notes files, concatenates up to 4 KB,
    and inserts one internal HumanMessage after the summary pair. An existing
    hint is replaced rather than duplicated. Fail-open.
    """
    try:
        from agent.tools.plan_notes.path import note_files, plan_notes_dir

        notes_dir = plan_notes_dir(session_id)
        files = note_files(session_id)
        if not files:
            return final_messages
        files.sort(
            key=lambda f: (f.stat().st_mtime, f.relative_to(notes_dir).as_posix()),
            reverse=True,
        )
        parts: list[str] = []
        used = 0
        for path in files:
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if not content:
                continue
            rel = path.relative_to(notes_dir).as_posix()
            header = f"### {rel}\n"
            separator = "\n\n" if parts else ""
            overhead = len((separator + header).encode("utf-8"))
            remaining = _MAX_THREAD_HINT_BYTES - used - overhead
            if remaining <= 0:
                break
            encoded = content.encode("utf-8")
            truncated = len(encoded) > remaining
            if truncated:
                content = _truncate_utf8(content, remaining)
            if not content:
                break
            parts.append(header + content)
            used += overhead + len(content.encode("utf-8"))
            if truncated:
                break
        if not parts:
            return final_messages
        hint = "\n\n".join(parts)
        cleaned = [message for message in final_messages if not _is_notes_hint_message(message)]
        insert_at = 0
        for index, message in enumerate(cleaned):
            if getattr(message, "additional_kwargs", {}).get("lc_source") == _SUMMARY_LC_SOURCE:
                insert_at = index + 1
        hint_msg = HumanMessage(
            content=f"{_NOTES_HINT_PREFIX}{hint}",
            metadata={
                "origin": "internal",
                "internal": True,
                _NOTES_HINT_META_KEY: True,
            },
        )
        logger.debug(
            "notes thread hint: {} file(s), {} bytes, session={}",
            len(parts),
            used,
            session_id,
        )
        return [*cleaned[:insert_at], hint_msg, *cleaned[insert_at:]]
    except Exception:  # noqa: BLE001 - a hint read must never break compression
        logger.debug("notes thread hint injection failed (fail-open) for {}", session_id)
        return final_messages


def _restore_recent_files(
    final_messages: list[BaseMessage],
    original_messages: Sequence[BaseMessage],
    session_id: str,
) -> list[BaseMessage]:
    """Re-read the most recently touched files from disk after compaction.

    ZCode parity (Layer 3): pick the 5 most recent files from ``read_state``,
    skip plan/MEMORY/instruction files and files still visible in the preserved
    tail, re-read FRESH content from disk, cap each at 5K tokens and the total
    at 50K tokens, inject as one internal HumanMessage, then refresh the
    read_state entries so the next compaction sees the fresh read.
    """
    try:
        from runtime.session.extraction import root_session_id

        root_sid = root_session_id(session_id)
        candidates = _candidate_restore_paths(original_messages, session_id, root_sid)
        if not candidates:
            return final_messages

        excluded = _restore_excluded_paths(root_sid)
        preserved = _preserved_file_paths(final_messages)

        import hashlib

        from agent.tools.pub_base import decode_text, note_read, revision_id
        from pub.func.estimate_tokens import estimate_text_tokens

        restore_blocks: list[str] = []
        total_tokens = 0
        for fpath, encoding in candidates:
            if len(restore_blocks) >= _POST_COMPACT_MAX_FILES:
                break
            if _is_excluded_restore_path(fpath, excluded, preserved):
                continue
            try:
                p = Path(fpath)
                if not p.is_file():
                    continue
                data = p.read_bytes()
                content = decode_text(data, encoding)
                tokens = estimate_text_tokens(content)
                if tokens > _POST_COMPACT_MAX_FILE_TOKENS:
                    content = truncate_by_tokens(content, _POST_COMPACT_MAX_FILE_TOKENS)
                    tokens = estimate_text_tokens(content)
                if total_tokens + tokens > _POST_COMPACT_MAX_TOTAL_TOKENS:
                    break
                restore_blocks.append(f"### {fpath}\n```\n{content}\n```")
                total_tokens += tokens
                # Refresh the license with the FRESH content so a post-restore
                # write is licensed against what was just injected — keeping the
                # file's own codec (a UTF-16 file stays UTF-16 on a later write).
                note_read(
                    session_id,
                    p,
                    revision_id(p.stat()),
                    encoding=encoding,
                    content_sha256=hashlib.sha256(data).hexdigest(),
                    read_at=time.time(),
                )
            except OSError:
                continue
        if not restore_blocks:
            return final_messages
        restore_text = (
            "[Post-compact file restore] — these files were recently read/written. "
            "Do NOT re-read them; the content below is current.\n\n" + "\n\n".join(restore_blocks)
        )
        restore_msg = HumanMessage(
            content=restore_text,
            metadata={"internal": True, "compress_exclude": True},
        )
        logger.debug(
            "post-compact file restore: {} files, ~{} tokens, session={}",
            len(restore_blocks),
            total_tokens,
            session_id,
        )
        return [restore_msg, *final_messages]
    except Exception:
        logger.debug("post-compact file restore failed (fail-open) for {}", session_id)
        return final_messages


PRESERVE_RATIO = SUMMARIZATION["preserve_ratio"]
MIN_PRESERVE_TOKENS = SUMMARIZATION["min_preserve_tokens"]
MAX_PRESERVE_TOKENS = SUMMARIZATION["max_preserve_tokens"]
PRUNE_PROTECT_TOKENS = SUMMARIZATION["prune_protect_tokens"]
PRUNE_MIN_REDUCTION_TOKENS = SUMMARIZATION["prune_min_reduction_tokens"]
TARGET_TRUNCATE_RATIO = SUMMARIZATION["target_truncate_ratio"]
MIN_OUTPUT_CHARS_TO_TRUNCATE = SUMMARIZATION["min_output_chars_to_truncate"]
MAX_TOOL_OUTPUT_TOKENS = SUMMARIZATION["max_tool_output_tokens"]
MIN_ARGS_CHARS_TO_TRUNCATE = SUMMARIZATION["min_args_chars_to_truncate"]
MAX_TOOL_ARGS_CHARS = SUMMARIZATION["max_tool_args_chars"]
PROTECTED_TOOLS = SUMMARIZATION["protected_tools"]


def _invalidate_compressed_read_licenses(
    messages_to_summarize: Sequence[BaseMessage],
    preserved: Sequence[BaseMessage],
    session_id: str,
) -> None:
    """Drop read licenses whose ``read_file`` result is being compressed away.

    ``write_file`` may only overwrite a file this session has read (the
    read-before-write license in ``read_state``). Summarization discards the
    ``read_file`` ToolMessage — the file content leaves the context window —
    while the license (a historical fact) would survive, letting the model
    blind-overwrite from a summary that mentions a path and nothing else.

    A license is dropped only when the file's read is in ``messages_to_summarize``
    and NOT in ``preserved``: licenses are keyed by the LATEST read, so a later
    read in the preserved tail still matches what the model can see.

    Fail-open by construction: a miss is the old behaviour (license survives),
    never a broken compression.
    """
    try:
        from agent.tools.pub_base import forget_license
        from agent.tools.pub_base.path_utils import resolve_workspace_path
        from runtime.session.project_dir import current_project_dir

        # Same resolution read_file itself used, so the keys match.
        root = current_project_dir(session_id)

        def _read_paths(messages: Sequence[BaseMessage]) -> set[Path]:
            paths: set[Path] = set()
            for message in messages:
                for tool_call in getattr(message, "tool_calls", None) or []:
                    if tool_call.get("name") != "read_file":
                        continue
                    file_path = (tool_call.get("args") or {}).get("file_path")
                    if not isinstance(file_path, str) or not file_path:
                        continue
                    try:
                        paths.add(resolve_workspace_path(file_path, root))
                    except Exception:
                        continue  # unreadable arg / out-of-bounds path: skip
            return paths

        summarized = _read_paths(messages_to_summarize)
        still_visible = _read_paths(preserved)
        for path in summarized - still_visible:
            forget_license(session_id, path)
    except Exception as exc:  # noqa: S110 — fail-open on purpose: never break compression
        logger.warning(
            "compression: failed to revoke file licenses session={}: {}", session_id, exc
        )


def _insert_reminder_snapshot(
    final_messages: list[BaseMessage],
    session_id: str,
) -> tuple[list[BaseMessage], dict[str, str]]:
    """Rebuild LIVE reminders between the summary pair and the preserved tail.

    Replaces the old "copy the last pre-cutoff reminder" approach: the snapshot
    is now rebuilt from current state (so a todo marked done during the window
    is not re-injected as pending). The returned hashes are committed by the
    caller AFTER ``_persist_system_prompt`` (which resets the throttle); doing
    it here would be wiped by that reset.

    Fail-open: a broken rebuild is simply "no snapshot" — compression always
    completes. Returns ``(final_messages, {})`` when the summarization branch
    did not run (no ``final_messages[:2]`` summary pair to anchor to).
    """
    if len(final_messages) < 2:
        return final_messages, {}
    try:
        from agent.middlewares.reminder_catalog import build_reminder_snapshot

        snapshot, hashes = build_reminder_snapshot(session_id, {"messages": final_messages})
    except Exception:  # noqa: BLE001 - fail-open: a snapshot must never block compression
        logger.debug("compression: reminder snapshot unavailable; continuing without it")
        return final_messages, {}
    if not snapshot:
        return final_messages, {}
    # summary pair = final_messages[:2]; preserved tail follows it. Inserting
    # here keeps the timeline summary → snapshot → newer preserved reminders.
    return [*final_messages[:2], *snapshot, *final_messages[2:]], hashes


class CompressionMixin:
    """Budget-based cutoff, multi-strategy pipeline, under-lock application."""

    # Cross-mixin contract: the composed ``Summarization`` provides these (each
    # one is defined in a sibling mixin or in the composition root). Declaring
    # them here lets this mixin be analysed on its own.
    _main_llm_context_window: int | None
    _need_update_system_prompt: bool
    _truncator: MessageTruncator
    _orphan_repairer: OrphanPairRepairer
    _estimate_tokens: Callable[[Sequence[BaseMessage]], int]
    _create_summary: Callable[..., SummaryDoc | str]
    _acreate_summary: Callable[..., Awaitable[SummaryDoc | str]]
    _build_new_messages: Callable[[SummaryDoc | str], list[BaseMessage]]
    _record_compression: Callable[..., None]
    _rebuild_system_prompt: Callable[[str], str]
    _persist_system_prompt: Callable[[str, str], None]
    _fire_compression_reviews: Callable[..., None]

    def _session_context_window(self, session_id: str = "") -> int:
        """The context window for THIS session (a declared override wins).

        The env ``MAIN_LLM_MAX_TOKEN`` is the process default; a per-session
        model profile may declare a SMALLER ``context_window``. Compression
        must budget against the window the session actually runs on, otherwise
        a model downshift over-commits until the provider rejects the request.
        """
        override = state_register_mem.get_state(session_id, StateKey.LLM_MAIN_MODEL, None)
        if isinstance(override, dict):
            raw = override.get("context_window")
            if raw:
                try:
                    value = int(raw)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    return value
        return int(self._main_llm_context_window or 0)

    @staticmethod
    def _max_output_for_line() -> int | None:
        try:
            from models.LLMs.main_llm import get_max_output_tokens

            return get_max_output_tokens()
        except Exception:  # noqa: BLE001 - a model import problem must not break compaction
            return None

    def _output_reserve(self, session_id: str = "") -> int:
        """Tokens reserved for the model's output side (ZCode outputReserve).

        The provider's context window is shared by input + output. When an
        explicit output cap is configured, the compaction threshold must leave
        it free; an unset cap keeps the legacy formula (M3: reserve 0).
        """
        max_output = self._max_output_for_line()
        if not max_output or max_output <= 0:
            return 0
        ctx = self._session_context_window(session_id) or max_output
        return min(int(max_output), int(ctx))

    def _has_output_cap(self) -> bool:
        """Whether the absolute window - max_output line applies."""
        max_output = self._max_output_for_line()
        return bool(max_output and max_output > 0)

    def _compression_threshold(self, session_id: str = "") -> int:
        """Absolute prompt-token line: window - max_output, else 80% of window."""
        return resolve_compression_threshold(
            self._session_context_window(session_id), self._max_output_for_line()
        )[0]

    def _truncate_threshold(self, session_id: str = "") -> int:
        """Soft preemptive-truncate line, proportional to the compression line."""
        return resolve_truncate_threshold(self._compression_threshold(session_id))

    def _effective_context_window(self, session_id: str = "") -> int:
        """Context window minus the output reserve (0 when unconfigured)."""
        ctx = self._session_context_window(session_id)
        return max(int(ctx) - self._output_reserve(session_id), 0)

    def _calculate_preserve_budget(self, session_id: str = "") -> int:
        ctx = self._effective_context_window(session_id)
        if ctx:
            budget = int(ctx * PRESERVE_RATIO)
            return min(MAX_PRESERVE_TOKENS, max(MIN_PRESERVE_TOKENS, budget))
        return MIN_PRESERVE_TOKENS

    @property
    def _compaction_lock(self) -> CompactionLock:
        cached = self.__dict__.get("_compaction_lock_instance")
        if cached is None:
            cached = CompactionLock()
            self.__dict__["_compaction_lock_instance"] = cached
        return cached

    def _apply_compression(
        self,
        request: ModelRequest[ContextT],
        session_id: str,
    ) -> ModelRequest[ContextT]:
        """Serialize per-session compactions; fail-open."""
        try:
            with self._compaction_lock.acquire_sync(session_id):
                return self._apply_compression_under_lock(request, session_id)
        except CompactionLockError as exc:
            logger.warning("compaction lock unavailable, skipping compression: {}", exc)
            return request

    async def _aapply_compression(
        self,
        request: ModelRequest[ContextT],
        session_id: str,
    ) -> ModelRequest[ContextT]:
        """Async twin of _apply_compression: same lock, fail-open on timeout."""
        try:
            async with self._compaction_lock.acquire(session_id):
                return await self._aapply_compression_under_lock(request, session_id)
        except CompactionLockError as exc:
            logger.warning("compaction lock unavailable, skipping compression: {}", exc)
            return request

    def _apply_compression_under_lock(
        self,
        request: ModelRequest[ContextT],
        session_id: str,
    ) -> ModelRequest[ContextT]:
        original_messages: list[AnyMessage] = request.state.get("messages", [])
        recovery_ctx = self._capture_recovery_context(original_messages, session_id)

        current_messages, non_llm_reduced = self._run_non_llm_strategies(
            list(original_messages),
            session_id,
            tools_by_name=self._tools_by_name(request),
        )
        strategy_used = "non_llm" if non_llm_reduced > 0 else None

        current_tokens = self._estimate_tokens(current_messages)
        skip_llm = state_register_mem.get_state(session_id, _SKIP_LLM_KEY, False)
        budget = self._calculate_preserve_budget(session_id)
        # Set only when a summary pair was actually built — the reminder
        # snapshot anchors to ``final_messages[:2]`` and must not run when the
        # cut-off branch was skipped (no summary pair to place it after).
        snapshot_window: tuple[list[BaseMessage], list[BaseMessage]] | None = None

        if current_tokens > budget * 1.2 or skip_llm or non_llm_reduced == 0:
            cutoff = self._determine_cutoff(current_messages, session_id)
            if cutoff > 0:
                messages_to_summarize = current_messages[:cutoff]
                preserved = current_messages[cutoff:]
                _invalidate_compressed_read_licenses(messages_to_summarize, preserved, session_id)
                messages_to_summarize = offload_inline_media(messages_to_summarize, session_id)
                snapshot_window = (messages_to_summarize, preserved)

                self._fire_compression_reviews(session_id, original_messages, messages_to_summarize)

                if skip_llm:
                    filtered = _filter_summary_messages(messages_to_summarize)
                    summary_text = _build_static_fallback_summary(filtered)
                    strategy_used = "fallback"
                else:
                    summary_text = self._create_summary(
                        messages_to_summarize, session_id=session_id
                    )
                    strategy_used = "llm_summary"

                new_messages = self._build_new_messages(summary_text)
                final_messages = [*new_messages, *preserved]
            else:
                final_messages = current_messages
                strategy_used = strategy_used or "noop"
        else:
            final_messages = current_messages
            strategy_used = strategy_used or "non_llm_sufficient"

        if self._estimate_tokens(final_messages) > budget * 2:
            final_messages = self._aggressive_truncate(final_messages)
            strategy_used = "aggressive"

        final_messages = self._truncate_summary_messages(final_messages)

        # Snapshot goes in AFTER truncation (never clipped), before recovery
        # context rewrites the summary's file section. See helper for fail-open.
        snapshot_hashes: dict[str, str] = {}
        if snapshot_window is not None:
            final_messages, snapshot_hashes = _insert_reminder_snapshot(final_messages, session_id)

        if recovery_ctx:
            final_messages = self._inject_recovery_context(final_messages, recovery_ctx, session_id)

        final_messages = _restore_recent_files(final_messages, original_messages, session_id)
        final_messages = _inject_subagent_task_anchor(final_messages, original_messages)
        final_messages = _restore_notes_thread_hint(final_messages, session_id)

        self._record_compression(session_id, original_messages, final_messages, strategy_used)
        self._compaction_just_happened = True
        self._compress_last_turn = False

        system_prompt: str | None = None
        if self._need_update_system_prompt:
            system_prompt = self._rebuild_system_prompt(session_id)
            self._persist_system_prompt(session_id, system_prompt)
            # persist resets the reminder throttle; re-anchor the rebuilt
            # snapshot so the next user turn does not re-inject the same text.
            if snapshot_hashes:
                from agent.middlewares.reminder_catalog import commit_reminder_snapshot

                commit_reminder_snapshot(session_id, snapshot_hashes)

        override_kwargs: dict[str, Any] = {
            "messages": cast("list[AnyMessage]", final_messages),
        }
        if system_prompt:
            override_kwargs["system_message"] = SystemMessage(content=system_prompt)
        return request.override(**override_kwargs)

    async def _aapply_compression_under_lock(
        self,
        request: ModelRequest[ContextT],
        session_id: str,
    ) -> ModelRequest[ContextT]:
        """Async twin of the under-lock pipeline; runs on the event loop.

        Every blocking call below (media-offload file writes, compression
        bookkeeping SQLite, memory reload + prompt rebuild, prompt persistence)
        is offloaded with ``asyncio.to_thread`` — none may run on the loop
        thread.
        """
        original_messages: list[AnyMessage] = request.state.get("messages", [])
        recovery_ctx = self._capture_recovery_context(original_messages, session_id)

        current_messages, non_llm_reduced = self._run_non_llm_strategies(
            list(original_messages),
            session_id,
            tools_by_name=self._tools_by_name(request),
        )
        strategy_used = "non_llm" if non_llm_reduced > 0 else None

        current_tokens = self._estimate_tokens(current_messages)
        skip_llm = state_register_mem.get_state(session_id, _SKIP_LLM_KEY, False)
        budget = self._calculate_preserve_budget(session_id)
        # See the sync twin: the snapshot anchors to the summary pair built in
        # the cut-off branch only.
        snapshot_window: tuple[list[BaseMessage], list[BaseMessage]] | None = None

        if current_tokens > budget * 1.2 or skip_llm or non_llm_reduced == 0:
            cutoff = self._determine_cutoff(current_messages, session_id)
            if cutoff > 0:
                messages_to_summarize = current_messages[:cutoff]
                preserved = current_messages[cutoff:]
                _invalidate_compressed_read_licenses(messages_to_summarize, preserved, session_id)
                messages_to_summarize = await asyncio.to_thread(
                    offload_inline_media, messages_to_summarize, session_id
                )
                snapshot_window = (messages_to_summarize, preserved)

                self._fire_compression_reviews(session_id, original_messages, messages_to_summarize)

                if skip_llm:
                    filtered = _filter_summary_messages(messages_to_summarize)
                    summary_text = _build_static_fallback_summary(filtered)
                    strategy_used = "fallback"
                else:
                    summary_text = await self._acreate_summary(
                        messages_to_summarize, session_id=session_id
                    )
                    strategy_used = "llm_summary"

                new_messages = self._build_new_messages(summary_text)
                final_messages = [*new_messages, *preserved]
            else:
                final_messages = current_messages
                strategy_used = strategy_used or "noop"
        else:
            final_messages = current_messages
            strategy_used = strategy_used or "non_llm_sufficient"

        if self._estimate_tokens(final_messages) > budget * 2:
            final_messages = self._aggressive_truncate(final_messages)
            strategy_used = "aggressive"

        final_messages = self._truncate_summary_messages(final_messages)

        # Snapshot after truncation, before recovery context (sync twin parity).
        snapshot_hashes: dict[str, str] = {}
        if snapshot_window is not None:
            final_messages, snapshot_hashes = _insert_reminder_snapshot(final_messages, session_id)

        if recovery_ctx:
            final_messages = self._inject_recovery_context(final_messages, recovery_ctx, session_id)

        final_messages = await asyncio.to_thread(
            _restore_recent_files, final_messages, original_messages, session_id
        )
        final_messages = _inject_subagent_task_anchor(final_messages, original_messages)
        final_messages = await asyncio.to_thread(
            _restore_notes_thread_hint, final_messages, session_id
        )

        await asyncio.to_thread(
            self._record_compression, session_id, original_messages, final_messages, strategy_used
        )
        self._compaction_just_happened = True
        self._compress_last_turn = False

        system_prompt: str | None = None
        if self._need_update_system_prompt:
            system_prompt = await asyncio.to_thread(self._rebuild_system_prompt, session_id)
            await asyncio.to_thread(self._persist_system_prompt, session_id, system_prompt)
            # persist resets the reminder throttle; re-anchor the rebuilt
            # snapshot so the next user turn does not re-inject the same text.
            if snapshot_hashes:
                from agent.middlewares.reminder_catalog import commit_reminder_snapshot

                commit_reminder_snapshot(session_id, snapshot_hashes)

        override_kwargs: dict[str, Any] = {
            "messages": cast("list[AnyMessage]", final_messages),
        }
        if system_prompt:
            override_kwargs["system_message"] = SystemMessage(content=system_prompt)
        return request.override(**override_kwargs)

    def _determine_cutoff(self, messages: list[BaseMessage], session_id: str = "") -> int:
        budget = self._calculate_preserve_budget(session_id)
        turns = split_into_turns(messages)

        total = 0
        cutoff = 0
        for turn in reversed(turns):
            size = self._estimate_tokens(turn.messages)
            if total + size <= budget:
                total += size
                cutoff = turn.start_idx
            else:
                remaining = budget - total
                split_idx = split_turn(turn, remaining, lambda msgs: self._estimate_tokens(msgs))
                if split_idx is not None:
                    cutoff = split_idx
                break

        cutoff = self._adjust_for_orphan_pairs(messages, cutoff)

        if not self._compress_last_turn:
            last_user_idx = next(
                (i for i in range(len(messages) - 1, -1, -1) if is_user_message(messages[i])),
                None,
            )
            if last_user_idx is not None and cutoff > last_user_idx:
                cutoff = last_user_idx

        return max(cutoff, 0)

    def _adjust_for_orphan_pairs(self, messages: list[BaseMessage], cutoff: int) -> int:
        return self._orphan_repairer.adjust(messages, cutoff)

    @staticmethod
    def _tools_by_name(request: Any) -> dict[str, Any]:
        tools = getattr(request, "tools", None)
        if not isinstance(tools, list):
            return {}
        return {str(getattr(tool, "name", "")): tool for tool in tools}

    def _run_non_llm_strategies(
        self,
        messages: list[BaseMessage],
        session_id: str,
        tools_by_name: dict[str, Any] | None = None,
    ) -> tuple[list[BaseMessage], int]:
        tools_by_name = tools_by_name or {}
        current = list(messages)
        total_reduced = 0

        current, reduced = prune_tool_outputs(
            current,
            protect_tokens=PRUNE_PROTECT_TOKENS,
            min_reduction_tokens=PRUNE_MIN_REDUCTION_TOKENS,
            protected_tools=set(PROTECTED_TOOLS),
            tools_by_name=tools_by_name,
        )
        total_reduced += reduced
        if reduced > 0:
            logger.debug("Prune reduced ~{} tokens, session={}", reduced, session_id)

        current_tokens = self._estimate_tokens(current)
        target = int(current_tokens * TARGET_TRUNCATE_RATIO)
        current, reduced = target_truncate_tool_outputs(
            current,
            target_reduction_tokens=target,
            min_output_chars=MIN_OUTPUT_CHARS_TO_TRUNCATE,
            max_output_tokens=MAX_TOOL_OUTPUT_TOKENS,
            protected_tools=set(PROTECTED_TOOLS),
        )
        total_reduced += reduced
        if reduced > 0:
            logger.debug("Target truncation reduced ~{} tokens, session={}", reduced, session_id)

        current, reduced = truncate_tool_args(
            current,
            max_args_chars=MAX_TOOL_ARGS_CHARS,
            min_args_chars=MIN_ARGS_CHARS_TO_TRUNCATE,
            protected_tools=set(PROTECTED_TOOLS),
        )
        total_reduced += reduced
        if reduced > 0:
            logger.debug("Tool args truncation reduced ~{} tokens, session={}", reduced, session_id)

        # Microcompact (ZCode parity): clear OLD tool results locally. It runs
        # after the existing non-LLM strategies and never removes messages.
        current, reduced = maybe_local_microcompact(
            current,
            auto_compact_threshold=self._calculate_preserve_budget(session_id) * 2,
            tools_by_name=tools_by_name,
            last_assistant_completed_at=state_register_mem.get_state(
                session_id, _LAST_ASSISTANT_COMPLETED_KEY, None
            ),
        )
        total_reduced += reduced
        if reduced > 0:
            logger.debug(
                "Microcompact cleared old tool results, ~{} tokens, session={}", reduced, session_id
            )

        return current, total_reduced

    def _aggressive_truncate(self, messages: list[BaseMessage]) -> list[BaseMessage]:
        return self._truncator.aggressive_truncate(messages)

    def _capture_recovery_context(self, messages: list[AnyMessage], session_id: str) -> dict:
        file_ops = _extract_file_operations(messages)
        previous_file_ops = state_register_mem.get_state(session_id, _PREVIOUS_FILE_OPS_KEY, None)
        state_register_mem.set_state(session_id, _PREVIOUS_FILE_OPS_KEY, file_ops)

        return {
            "file_ops": file_ops,
            "previous_file_ops": previous_file_ops,
        }

    def _inject_recovery_context(
        self, messages: list[BaseMessage], ctx: dict, session_id: str
    ) -> list[BaseMessage]:
        file_ops_section = _format_file_ops(ctx.get("file_ops", {}), ctx.get("previous_file_ops"))

        for i, m in enumerate(messages):
            if (
                isinstance(m, AIMessage)
                and getattr(m, "additional_kwargs", {}).get("lc_source") == _SUMMARY_LC_SOURCE
            ):
                existing = m.content if isinstance(m.content, str) else str(m.content)
                pattern = r"## Relevant Files\n.*?(?=\n## |\n---|\n</summary>|\Z)"
                if re.search(pattern, existing, re.DOTALL):
                    replacement = f"## Relevant Files\n{file_ops_section}"
                    new_content = re.sub(pattern, replacement, existing, flags=re.DOTALL)
                else:
                    new_content = existing.replace(
                        _SUMMARY_CLOSE_TAG,
                        f"\n## Relevant Files\n{file_ops_section}\n{_SUMMARY_CLOSE_TAG}",
                    )
                kwargs = dict(m.additional_kwargs)
                raw_doc = kwargs.get("summary_doc")
                if isinstance(raw_doc, dict):
                    kwargs["summary_doc"] = {
                        **raw_doc,
                        "relevant_files": _labeled_file_ops(file_ops_section),
                    }
                messages[i] = m.model_copy(
                    update={"content": new_content, "additional_kwargs": kwargs}
                )
                break

        return messages

    @staticmethod
    def _truncate_content(content: str, max_chars: int) -> str:
        return MessageTruncator.truncate_content(content, max_chars)

    def _truncate_summary_messages(self, messages: list[BaseMessage]) -> list[BaseMessage]:
        return self._truncator.truncate_summary_messages(messages)

    def _preemptive_truncate(
        self, messages: list[BaseMessage], session_id: str
    ) -> list[BaseMessage]:
        return self._truncator.preemptive_truncate(messages, session_id)

    @staticmethod
    def _find_tool_name(messages: list[BaseMessage], tool_msg: ToolMessage, tc_id: str) -> str:
        return find_tool_name(messages, tool_msg, tc_id)
