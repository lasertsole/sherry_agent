"""Bounded worker context for cross-card handoff."""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

from agent.tools.taskflow.clip import clip_sections, clip_text_head_tail

from . import store_sqlite
from .scope import validate_board_id, validate_task_id

BOARD_CONTEXT_MARKER = "<!-- sherry:board-context:{board_id}:{task_id} -->"
PARENT_PER_DEP_CHARS = 4000
PARENT_TOTAL_CHARS = 16000
COMMENT_LIMIT = 20
COMMENT_ITEM_CHARS = 1000
COMMENT_TOTAL_CHARS = 8000


def _parent_result_text(parent: dict[str, Any]) -> str:
    metadata = parent.get("metadata") or {}
    result = metadata.get("result")
    handoff = metadata.get("handoff")
    if result is None and parent.get("run_id"):
        try:
            from agent.tools.subagent.registry import get_run

            run = get_run(str(parent["run_id"]))
            if run is not None:
                result = run.completion.result_text
                handoff = handoff if handoff is not None else run.completion.handoff
        except Exception:  # noqa: BLE001 - snapshot remains usable without run record
            logger.debug("board parent run lookup failed", exc_info=True)
    parts: list[str] = []
    if result:
        parts.append(str(result))
    if handoff:
        try:
            rendered = json.dumps(handoff, ensure_ascii=False, indent=2, default=str)
        except (TypeError, ValueError):
            rendered = str(handoff)
        parts.append(f"handoff:\n{rendered}")
    return "\n\n".join(parts) if parts else "no result recorded"


def _render_parents(board_id: str, task_id: str) -> str:
    parents = store_sqlite.list_direct_parent_tasks(board_id, task_id)
    if not parents:
        return ""
    sections = [(str(p["task_id"]), _parent_result_text(p)) for p in parents]
    rendered = clip_sections(
        sections,
        per_dep_cap=PARENT_PER_DEP_CHARS,
        total_cap=PARENT_TOTAL_CHARS,
        source_label="the parent task metadata",
    )
    return "## Parent task results (point-in-time snapshots)\n\n" + "\n\n".join(rendered)


def _render_comments(board_id: str, task_id: str) -> str:
    comments = store_sqlite.list_task_comments(board_id, task_id, limit=COMMENT_LIMIT)
    if not comments:
        return ""
    chosen: list[str] = []
    total = 0
    for item in reversed(comments):
        body = clip_text_head_tail(str(item.get("body") or ""), COMMENT_ITEM_CHARS)
        line = f"- [{str(item.get('author') or 'unknown')}] {body}"
        if chosen and total + len(line) > COMMENT_TOTAL_CHARS:
            break
        chosen.append(line)
        total += len(line)
    chosen.reverse()
    omitted = len(comments) - len(chosen)
    if omitted > 0:
        chosen.insert(0, f"- [... {omitted} older comment(s) omitted ...]")
    return "## Comments\n\n" + "\n".join(chosen)


def _render_attachments(board_id: str, task_id: str) -> str:
    attachments = store_sqlite.list_task_attachments(board_id, task_id)
    if not attachments:
        return ""
    lines = [
        f"- {str(a.get('name') or '')} ({int(a.get('bytes') or 0)} B): {str(a.get('path') or '')}"
        for a in attachments[:20]
    ]
    return "## Attachments\n\n" + "\n".join(lines)


def build_board_worker_context(board_id: str, task_id: str) -> str:
    """Build the bounded Markdown context injected into a board worker's task."""
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    try:
        task = store_sqlite.get_task(board, tid)
    except Exception:  # noqa: BLE001 - context is best-effort
        logger.debug("board context task lookup failed for {}/{}", board, tid, exc_info=True)
        return ""
    if task is None:
        return ""
    header = "## Board Task\n\n" + "\n".join(
        [
            f"- board_id: {board}",
            f"- task_id: {tid}",
            f"- title: {str(task.get('title') or '')}",
        ]
    )
    parts = [header]
    try:
        attachments = _render_attachments(board, tid)
        if attachments:
            parts.append(attachments)
        parents = _render_parents(board, tid)
        if parents:
            parts.append(parents)
        comments = _render_comments(board, tid)
        if comments:
            parts.append(comments)
    except Exception:  # noqa: BLE001 - one bad section must not drop the task
        logger.debug("board context section failed for {}/{}", board, tid, exc_info=True)
    parts.append(
        "\n".join(
            [
                "## Board Coordination",
                "",
                f"- This worker owns board task {board}/{tid}.",
                "- Use `board_show(board_id, task_id)` to read another card in this board (read-only).",
                "- Use `board_comment(board_id, task_id, body)` to leave a handoff/decision on any card in this board.",
                "- Use `board_attach(board_id, task_id, paths)` to publish files for this card.",
                "- Private scratchpad/compression recovery: `notes` / `notes_inspect` (session-only).",
                "- Project-level findings: `share_finding` / `peers_findings` when available; root cards are not a separate findings board.",
                "- There is no automatic cross-card broadcast; read needed cards with `board_show`.",
            ]
        )
    )
    return "\n\n".join(parts)


def compose_board_task_prompt(board_id: str, task_id: str, body: str) -> str:
    """Append ``build_board_worker_context`` once; fail-open to *body*."""
    text = str(body or "")
    marker = BOARD_CONTEXT_MARKER.format(board_id=board_id, task_id=task_id)
    if marker in text:
        return text
    try:
        context = build_board_worker_context(board_id, task_id)
    except Exception:  # noqa: BLE001 - dispatch must not fail on context
        logger.debug("compose board task prompt failed for {}/{}", board_id, task_id, exc_info=True)
        return text
    if not context:
        return text
    return f"{text}\n\n{marker}\n{context}".strip()
