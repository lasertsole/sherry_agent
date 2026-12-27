"""Serializable board models and public-field whitelists."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .workflow import BoardColumn


class BoardTask(BaseModel):
    board_id: str
    task_id: str
    column: BoardColumn = BoardColumn.QUEUED
    title: str = ""
    body: str = ""
    functional_role: str = "executor"
    expert_id: str | None = None
    run_id: str | None = None
    flow_id: str | None = None
    session_id: str | None = None
    priority: int = 0
    created_at: float = 0.0
    updated_at: float = 0.0
    claim_owner: str | None = None
    claim_expires_at: float | None = None
    terminal_reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def public_dict(self) -> dict[str, Any]:
        """Whitelisted fields returned to tools/HTTP callers."""
        return {
            "board_id": self.board_id,
            "task_id": self.task_id,
            "column": self.column.value,
            "title": self.title,
            "body": self.body,
            "functional_role": self.functional_role,
            "expert_id": self.expert_id,
            "run_id": self.run_id,
            "flow_id": self.flow_id,
            "session_id": self.session_id,
            "priority": self.priority,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "terminal_reason": self.terminal_reason,
        }


class BoardEvent(BaseModel):
    event_id: int
    board_id: str
    task_id: str
    kind: str
    actor: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: float = 0.0


class BoardAttachment(BaseModel):
    board_id: str
    task_id: str
    name: str
    path: str
    bytes: int
    sha256: str
    created_at: float = 0.0
