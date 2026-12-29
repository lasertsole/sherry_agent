"""Shared subagent model family (``SUBAGENT_LLM_*``).

Both runtime modes (EXECUTOR / EXPLORE) use the same model/config so the shared
system prompt + full tool definitions form one prefix-cacheable prefix. Legacy
per-role environment families (``EXECUTOR_LLM_*`` / ``RESEARCHER_LLM_*`` /
``LIBRARIAN_LLM_*``) are mapped onto ``SUBAGENT_LLM_*`` through
``LLM_ENV_FAMILY_MIGRATION`` for read compatibility.
"""

from __future__ import annotations

from typing import Any

from models.LLMs.family_llm import build_family_llm, family_configured

__all__ = [
    "LLM_ENV_FAMILY_MIGRATION",
    "ROLE_LLM_FAMILIES",
    "build_role_llm",
    "role_family",
    "role_llm_configured",
]

#: Legacy per-role env prefixes mapped onto the unified subagent family.
LLM_ENV_FAMILY_MIGRATION: dict[str, str] = {
    "EXECUTOR_LLM": "SUBAGENT_LLM",
    "RESEARCHER_LLM": "SUBAGENT_LLM",
    "LIBRARIAN_LLM": "SUBAGENT_LLM",
    "EXPLORE_LLM": "SUBAGENT_LLM",
}

#: Role/mode name → its model-family prefix. All subagent modes share one.
ROLE_LLM_FAMILIES: dict[str, str] = {
    "executor": "SUBAGENT_LLM",
    "explore": "SUBAGENT_LLM",
    "general": "SUBAGENT_LLM",
    "researcher": "SUBAGENT_LLM",
    "librarian": "SUBAGENT_LLM",
}


def role_family(role: str) -> str | None:
    """The family prefix serving *role*, or ``None`` for an unmapped role."""
    return ROLE_LLM_FAMILIES.get(str(role).strip().lower())


def role_llm_configured(role: str) -> bool:
    """Whether the shared subagent family is deliberately configured."""
    family = role_family(role)
    return bool(family and family_configured(family))


def build_role_llm(role: str, temperature: float | None = None) -> Any:
    """Create a fresh model for the subagent family, falling back to MAIN."""
    family = role_family(role)
    if family is None:
        raise ValueError(f"no subagent model family for role {role!r}")
    return build_family_llm(family, temperature, fallback="main")
