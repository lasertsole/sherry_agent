"""Create a session whose settings are a one-time snapshot of an expert."""

from __future__ import annotations

import uuid
from typing import Any

from loguru import logger

from pub.func.validator.session_id import is_safe_session_id
from runtime import StateKey
from server.service.session_settings_kv import write_value

__all__ = ["SessionFromExpertError", "create_session_from_expert"]


class SessionFromExpertError(ValueError):
    """The expert or the requested session id was invalid."""


def create_session_from_expert(
    expert_name: str,
    *,
    session_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Write expert config into a new session's state register."""
    try:
        from agent.tools.expert_registry import ExpertRegistryError, load_expert
    except Exception as exc:  # pragma: no cover - registry import is stable
        raise SessionFromExpertError("expert registry unavailable") from exc

    try:
        expert = load_expert(str(expert_name or "").strip())
    except ExpertRegistryError as exc:
        raise SessionFromExpertError(str(exc)) from exc

    new_id = str(session_id or uuid.uuid4()).strip()
    if not is_safe_session_id(new_id):
        raise SessionFromExpertError("invalid session_id")

    config: dict[str, Any] = {"skills": list(expert.skills), "source": "expert"}
    if expert.persona_prompt:
        config["persona_prompt"] = expert.persona_prompt
    if title:
        config["title"] = str(title).strip()
    write_value(new_id, StateKey.AGENT_CONFIG, config)
    if expert.model:
        write_value(new_id, StateKey.LLM_MAIN_MODEL, expert.model)
    if expert.thinking:
        write_value(new_id, StateKey.LLM_THINKING_ENABLED, expert.thinking)
    # The session is bound to the expert's private skill tree (one-time copy).
    write_value(new_id, StateKey.EXPERT_ID, expert.name)
    if expert.iteration_budget:
        write_value(
            new_id,
            StateKey.EXPERT_CONFIG_OVERRIDE,
            {
                "iteration_budget": expert.iteration_budget,
                "max_output_tokens": expert.max_output_tokens,
                "context_window": expert.context_window,
            },
        )
    logger.info("Session {} created from expert {}", new_id, expert.name)
    return {
        "session_id": new_id,
        "expert_id": expert.name,
        "title": str(title or expert.name).strip(),
        "model": expert.model or "",
        "skills": list(expert.skills),
    }
