"""Read the current user task for TaskFlow requirement propagation.

The main agent's ``taskflow(action="plan")`` goal is a short summary: it can
drop clauses from the real user request before any child is spawned (measured:
an ``alias_style`` requirement vanished from the plan and every child task).
TaskFlow therefore carries the session's current user message as the
authoritative source task into the planner and every step child.
"""

from __future__ import annotations

import re
from typing import Any

#: Bound the injected source task so an oversized pasted prompt cannot flood
#: every child task. Long enough for real coding specs; requirements at the
#: tail stay visible through the checklist extraction.
SOURCE_TASK_MAX_CHARS = 16_000

#: Bound the extracted hard-constraint list so a pasted prompt cannot flood the
#: planner / child task.
_MAX_HARD_CONSTRAINTS = 32
_MAX_HARD_CONSTRAINT_CHARS = 500

_HARD_CONSTRAINT_PATTERN = re.compile(
    r"(?i)(?:"
    r"\bdo\s+not\b|\bdon't\b|\bnever\b|\bmust\s+not\b|\bshould\s+not\b|"
    r"\bwithout\s+modifying\b|\bonly\s+(?:modify|edit|change|touch|update)\b|"
    r"\bno\s+changes?\s+to\b|"
    r"不要|不得|不能|禁止|请勿|只能修改|仅修改|只允许修改|仅允许修改"
    r")"
)
_BULLET_PREFIX = re.compile(r"^(?:[-*•]|\d+[.)])\s+")


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                text = str(item.get("text") or "").strip()
                if text:
                    parts.append(text)
        return "\n".join(parts).strip()
    return str(content or "").strip()


def _truncate_source_task(text: str, limit: int = SOURCE_TASK_MAX_CHARS) -> str:
    """Bound *text* while keeping a harness wrapper tail's constraints visible.

    A plain ``text[:limit]`` slices off the ``---`` wrapper tail (which often
    carries constraints such as "do not modify tests") on long instructions.
    Keep the head and the beginning of the wrapper tail with a middle omitted
    marker; text without a wrapper keeps the historical head slice.
    """
    if len(text) <= limit:
        return text
    marker = "\n---\n"
    idx = text.find(marker)
    if idx < 0:
        return text[:limit]
    core = text[:idx].strip()
    tail = text[idx:]
    if len(core) + len(tail) <= limit:
        return text
    separator = "\n...[middle omitted]...\n"
    tail_budget = min(len(tail), max(2_000, limit // 3))
    head_budget = max(0, limit - tail_budget - len(separator))
    if len(core) <= head_budget:
        head = core
        tail_budget = min(len(tail), max(0, limit - len(separator) - len(head)))
    else:
        head = core[:head_budget]
    if tail_budget <= 0:
        return head or text[:limit]
    return f"{head}{separator}{tail[:tail_budget]}"


def read_current_user_task(session_id: str) -> str:
    """Return the session's latest human-authored user message, or ``""``.

    Fail-open: no session, absent message storage, or a read error all return
    an empty string so TaskFlow continues with its existing texts. Long
    messages keep a bounded head plus the harness wrapper tail so hard
    constraints survive the cap.
    """
    sid = (session_id or "").strip()
    if not sid:
        return ""
    try:
        from context_engine.store.core import get_latest_user_message

        row = get_latest_user_message(sid)
    except Exception:  # noqa: BLE001 - requirement propagation is best effort
        return ""
    if not isinstance(row, dict):
        return ""
    text = _content_text(row.get("content"))
    return _truncate_source_task(text) if text else ""


def source_task_core(source_task: str) -> str:
    """The task instruction without an appended harness/wrapper tail.

    Coding harnesses commonly append a ``---`` section with checkout/internet
    notes after the real task. Those notes can contradict a plan step (for
    example "do not modify test files" beside a test-writing step), so the
    planner gets the portion before the first horizontal rule, with any
    explicit acceptance checklist carried separately by the dispatch path.
    """
    text = (source_task or "").strip()
    if "\n---\n" in text:
        head = text.split("\n---\n", 1)[0].strip()
        if head:
            return head
    return text


def split_source_task(source_task: str) -> tuple[str, list[str]]:
    """Return ``(core_task, hard_constraints)`` from the full source task.

    ``core_task`` keeps :func:`source_task_core`'s historical wrapper-truncation
    semantics.  ``hard_constraints`` scans the full original text (before and
    after the ``---`` harness wrapper) line by line for explicit negative or
    scope constraints, preserving the original wording.
    """
    text = (source_task or "").strip()
    if not text:
        return "", []
    core = _truncate_source_task(source_task_core(text))
    constraints: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = _BULLET_PREFIX.sub("", raw_line.strip()).strip()
        if not line or line in {"---", "***"}:
            continue
        if not _HARD_CONSTRAINT_PATTERN.search(line):
            continue
        if len(line) > _MAX_HARD_CONSTRAINT_CHARS:
            line = line[: _MAX_HARD_CONSTRAINT_CHARS - 1] + "…"
        key = line.casefold()
        if key in seen:
            continue
        seen.add(key)
        constraints.append(line)
        if len(constraints) >= _MAX_HARD_CONSTRAINTS:
            break
    return core, constraints


def source_task_requirements(source_task: str) -> tuple[str, list[str]]:
    """Alias for :func:`split_source_task` used by planner / dispatch paths."""
    return split_source_task(source_task)


def format_hard_constraints(constraints: list[str] | tuple[str, ...] | None) -> str:
    """Render hard constraints as a bullet block (empty string when none)."""
    items = [str(item).strip() for item in (constraints or []) if str(item).strip()]
    if not items:
        return ""
    return "\n".join(f"- {item}" for item in items)


def source_task_clauses(source_task: str) -> list[str]:
    """Decidable requirements from the original task, in source order."""
    text = (source_task or "").strip()
    if not text:
        return []
    from agent.tools.taskflow.checklist_extractor import (
        extract_acceptance_checklist,
        extract_explicit_checklist,
    )

    explicit = extract_explicit_checklist(text)
    if explicit:
        return explicit
    return extract_acceptance_checklist(source_task_core(text))
