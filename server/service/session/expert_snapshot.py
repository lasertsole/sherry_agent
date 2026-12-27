"""Draft an ExpertConfig from an existing session's settings."""

from __future__ import annotations

from typing import Any

from runtime import StateKey
from server.service.session.settings_kv import read_value

__all__ = ["build_expert_snapshot"]


def build_expert_snapshot(session_id: str, title: str | None = None) -> dict[str, Any]:
    """Build a non-persisted expert draft from session state.

    Only settings Sherry actually persists are extracted; missing values are
    left empty so the confirm dialog can show an honest summary instead of
    inventing a persona.
    """
    agent_config = read_value(session_id, StateKey.AGENT_CONFIG)
    if not isinstance(agent_config, dict):
        agent_config = {}
    raw_skills = agent_config.get("skills")
    skills = raw_skills if isinstance(raw_skills, list) else []
    persona = agent_config.get("persona_prompt") or agent_config.get("persona") or ""
    name = str(title or "").strip() or session_id
    return {
        "name": name,
        "description": f"从会话 {session_id} 创建",
        "persona_prompt": str(persona or ""),
        "model": str(read_value(session_id, StateKey.LLM_MAIN_MODEL) or ""),
        "thinking": str(read_value(session_id, StateKey.LLM_THINKING_ENABLED) or ""),
        "functional_role": "executor",
        "depth": "",
        "skills": [str(skill) for skill in skills],
        "mcp_servers": [],
        "tools_allow": [],
        "step_timeout_seconds": 0,
        "goal_max_turns": 0,
        "iteration_budget": 0,
        "max_output_tokens": 0,
        "context_window": 0,
    }
