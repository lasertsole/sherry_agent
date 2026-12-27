"""Presentation and budget/eviction policy for the curated memory stores.

Extracted from ``MemoryStore`` so prompt-block rendering, CJK-weighted char
accounting and usage-aware eviction are testable in isolation from SQLite
persistence and tool dispatch. All helpers are stateless policy methods;
``MemoryStore`` owns the mutable limits and repository and delegates here.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from config.features import TOKEN_ESTIMATION
from pub.func.cjk import count_cjk

ENTRY_DELIMITER = "\n§\n"
# CJK chars consume roughly ``chars_per_token / chars_per_token_cjk`` times the
# tokens of an ASCII char (default 4/2 = 2). Weighted counts give CJK and ASCII
# the same effective token budget under one shared char limit.
_CJK_WEIGHT = TOKEN_ESTIMATION["chars_per_token"] / TOKEN_ESTIMATION["chars_per_token_cjk"]


def entry_date(created_at: int | None) -> str:
    """UTC calendar date for a provenance marker (epoch milliseconds)."""
    if not created_at:
        return "unknown"
    try:
        return datetime.fromtimestamp(created_at / 1000, tz=UTC).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "unknown"


class MemoryBudget:
    """CJK-weighted char accounting and least-active eviction policy."""

    @staticmethod
    def weighted_char_count(text: str) -> int:
        """CJK-weighted character count used by every memory char limit.

        A CJK char costs roughly ``chars_per_token / chars_per_token_cjk`` times
        the tokens of an ASCII char (4/2 = 2 by default), so it is counted as
        that many "weighted chars". ASCII (and the ``§`` delimiter) stay at 1.
        """
        if not text:
            return 0
        cjk = count_cjk(text)
        non_cjk = len(text) - cjk
        return int(non_cjk + cjk * _CJK_WEIGHT)

    @staticmethod
    def joined(contents: list[str]) -> str:
        """Join entry contents with the stable delimiter."""
        return ENTRY_DELIMITER.join(contents)

    @staticmethod
    def char_count(contents: list[str]) -> int:
        """Weighted size of the rendered contents (0 when empty)."""
        if not contents:
            return 0
        return MemoryBudget.weighted_char_count(MemoryBudget.joined(contents))

    @staticmethod
    def age_key(entry: dict[str, Any]) -> tuple[int, int, int]:
        """Least-active first: idle time, then usage, then creation/id."""
        return (
            int(entry.get("last_used") or entry.get("created_at") or 0),
            int(entry.get("usage_count") or 0),
            int(entry.get("id") or 0),
        )

    @staticmethod
    def context_epoch_for(origin_session: str | None) -> int:
        """The writer session's current compaction epoch (0 when unknown)."""
        if not origin_session:
            return 0
        try:
            from runtime.session.state_register import get_context_epoch

            return int(get_context_epoch(origin_session)[0])
        except Exception:  # noqa: BLE001 - an unknown epoch is not a write failure
            return 0

    @staticmethod
    def evict_least_active_to_fit(
        entries: list[dict[str, Any]],
        limit: int,
        *,
        archive_entry: Callable[[int, str], Any] | None = None,
        reason: str = "evicted",
        archive: bool = True,
        max_entries: int | None = None,
    ) -> list[dict[str, Any]]:
        """Remove least-active entries (in place) until the joined text fits.

        Stops at one persisted entry so a single oversized entry is reported
        instead of silently removed. FACTS uses this usage-aware order; the old
        behavior was strictly oldest-first. ``archive_entry`` receives
        ``(entry_id, reason)`` for each persisted victim when ``archive`` is
        True. Passing ``archive=False`` lets a caller compute the victim set and
        only commit it when the add is actually accepted.
        """
        evicted: list[dict[str, Any]] = []
        # Only persisted rows are candidates: the caller's new-entry stub (no
        # ``id``) must never be chosen, or the add would evict the very entry
        # it is about to insert and still exceed the limit.
        while len(entries) > 1 and (
            MemoryBudget.weighted_char_count(MemoryBudget.joined([e["content"] for e in entries]))
            > limit
            or (max_entries is not None and len(entries) > max_entries)
        ):
            candidates = [entry for entry in entries if "id" in entry]
            if not candidates:
                break
            victim = min(candidates, key=MemoryBudget.age_key)
            entries.remove(victim)
            if archive and archive_entry is not None:
                archive_entry(int(victim["id"]), reason)
            evicted.append(victim)
        return evicted


class MemoryRenderer:
    """Prompt-block rendering and tool-response formatting for memory stores."""

    @staticmethod
    def render_entry(entry: dict[str, Any]) -> str:
        """Entry text plus its provenance marker (only when origin is known)."""
        content = entry["content"]
        origin = entry.get("origin_session")
        if not origin:
            return content
        used = int(entry.get("usage_count") or 0)
        return (
            f"{content}\n"
            f"[origin: {origin}, created: {entry_date(entry.get('created_at'))}, used: {used}x]"
        )

    @staticmethod
    def render_block(target: str, entries: list[dict[str, Any]], limit: int) -> str:
        """Render a system prompt block with header, usage indicator and origins.

        An empty store renders to "" — callers skip falsy block strings, so an
        empty store never injects an empty header-only block.
        """
        contents = [entry["content"] for entry in entries]
        if not contents:
            return ""
        current = MemoryBudget.char_count(contents)
        pct = min(100, int((current / limit) * 100)) if limit > 0 else 0
        content = ENTRY_DELIMITER.join(MemoryRenderer.render_entry(entry) for entry in entries)

        if target == "user":
            header = f"USER PROFILE (who the user is) [{pct}% — {current:,}/{limit:,} chars]"
        elif target == "facts":
            header = f"FACTS (system-level pitfalls and conventions) [{pct}% — {current:,}/{limit:,} chars]"
        else:
            header = f"MEMORY (your personal notes) [{pct}% — {current:,}/{limit:,} chars]"

        separator = "═" * 46
        return f"{separator}\n{header}\n{separator}\n{content}"

    @staticmethod
    def index_block(target: str, entries: list[dict[str, Any]]) -> str | None:
        """Compact prompt block for semantic mode: counts + latest entries."""
        if not entries:
            return None
        lines = [f"## {target} memory index ({len(entries)} entries)"]
        for entry in entries[-3:]:
            first = str(entry.get("content") or "").strip().splitlines()
            preview = (first[0] if first else "").strip()
            if len(preview) > 120:
                preview = preview[:120] + "…"
            used = int(entry.get("usage_count") or 0)
            lines.append(f"- (used {used}x) {preview}")
        lines.append(
            "Use memory(action='recall', query='…') or memory(action='read') to fetch full entries."
        )
        return "\n".join(lines)

    @staticmethod
    def success_response(
        target: str,
        entries: list[dict[str, Any]],
        limit: int,
        message: str | None = None,
    ) -> dict[str, Any]:
        """Tool response payload with usage percentage and current entries."""
        current = MemoryBudget.char_count([entry["content"] for entry in entries])
        pct = min(100, int((current / limit) * 100)) if limit > 0 else 0
        resp: dict[str, Any] = {
            "success": True,
            "target": target,
            "entries": [entry["content"] for entry in entries],
            "usage": f"{pct}% — {current:,}/{limit:,} chars",
            "entry_count": len(entries),
        }
        if message:
            resp["message"] = message
        return resp

    @staticmethod
    def target_for_entry(entry: str) -> str:
        """Route a flushed entry to its target.

        ``User:``-prefixed entries (case-insensitive, any spaces before the
        colon) belong in ``user``; everything else goes to ``memory``.
        """
        return "user" if re.match(r"^\s*user\s*:", entry, re.IGNORECASE) else "memory"

    @staticmethod
    def infer_entry_type(target: str, content: str) -> str | None:
        """Best-effort entry classification from target and content prefix."""
        if target == "user":
            return "user"
        if target == "facts":
            return "system"
        match = re.match(r"^\s*([A-Za-z ]+)\s*:", content)
        if not match:
            return "project"
        prefix = match.group(1).strip().lower()
        if prefix == "user":
            return "user"
        if prefix in {"feedback", "correction", "preference"}:
            return "feedback"
        if prefix in {"reference", "tool", "environment"}:
            return "reference"
        return "project"
