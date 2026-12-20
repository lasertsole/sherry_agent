"""Read the current user task for TaskFlow requirement propagation.

The main agent's ``taskflow(action="plan")`` goal is a short summary: it can
drop clauses from the real user request before any child is spawned (measured:
an ``alias_style`` requirement vanished from the plan and every child task).
TaskFlow therefore carries the session's current user message as the
authoritative source task into the planner and every step child.
"""

from __future__ import annotations

from typing import Any

#: Bound the injected source task so an oversized pasted prompt cannot flood
#: every child task. Long enough for real coding specs; requirements at the
#: tail stay visible through the checklist extraction.
SOURCE_TASK_MAX_CHARS = 16_000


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


def read_current_user_task(session_id: str) -> str:
    """Return the session's latest human-authored user message, or ``""``.

    Fail-open: no session, absent message storage, or a read error all return
    an empty string so TaskFlow continues with its existing texts.
    """
    sid = (session_id or "").strip()
    if not sid:
        return ""
    try:
        from context_engine.store.core import get_messages_by_lastest_n_turns

        rows = get_messages_by_lastest_n_turns(sid, last_n=1, only_eligible=True)
    except Exception:  # noqa: BLE001 - requirement propagation is best effort
        return ""
    for row in rows or []:
        if not isinstance(row, dict) or row.get("role") != "human":
            continue
        origin = row.get("origin")
        if origin not in (None, "user"):
            continue
        text = _content_text(row.get("content"))
        if text:
            return text[:SOURCE_TASK_MAX_CHARS]
    return ""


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
