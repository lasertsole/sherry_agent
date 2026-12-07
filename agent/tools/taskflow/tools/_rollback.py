"""Fail-open file rollback for a cancelled TaskFlow (internal module)."""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from ..evidence_collector import read_flow_evidence


async def rollback_flow_files(
    flow_id: str, session_id: str, state: dict[str, Any]
) -> dict[str, Any]:
    """Roll back files changed during *flow_id*, off the event loop.

    Flow-scoped evidence selects the precise file set when available; an empty
    evidence set falls through to the full shadow-git window. Any failure is
    reported as a structured reason — cancellation itself must never fail.
    """
    marker = state.get("start_checkpoint")
    if not isinstance(marker, dict) or not marker.get("commit"):
        return {"restored": False, "reason": "no_start_checkpoint"}
    try:
        paths = read_flow_evidence(flow_id) or None
    except Exception as exc:  # noqa: BLE001 - evidence is only an optimizer
        logger.warning("TaskFlow '{}': evidence read failed (fail-open): {}", flow_id, exc)
        paths = None
    from agent.tools.pub_base.shadow_git import restore_flow

    return await asyncio.to_thread(restore_flow, session_id, marker, flow_id=flow_id, paths=paths)


def format_rollback_note(result: dict[str, Any]) -> str:
    """Short human-readable suffix for the cancel tool's response."""
    if result.get("restored"):
        return (
            f"; files_rolled_back={len(result.get('restored_files') or [])}, "
            f"files_removed={len(result.get('removed') or [])}, "
            f"precise={bool(result.get('precise'))}"
        )
    return f"; file_rollback_skipped={result.get('reason', 'unknown')}"
