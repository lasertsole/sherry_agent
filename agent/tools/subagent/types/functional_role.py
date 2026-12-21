"""Functional role/mode enum for sub-agents — orthogonal to depth-based roles.

Two runtime modes share one role definition, tool face, system prompt and LLM:
``EXECUTOR`` has full tool access, ``EXPLORE`` is read-only and enforced by the
``SubagentToolRoleGate`` middleware. Depth roles (MAIN/ORCHESTRATOR/LEAF) drive
spawn permissions and scopes.
"""

from enum import StrEnum


class FunctionalRole(StrEnum):
    """Runtime mode of a sub-agent worker.

    EXECUTOR: full tool access (read/write/modify, terminal, Python REPL, web,
        code-intel with write, PTC). Also the default/fallback mode.
    EXPLORE: read-only mode; write tools, PTC and non-dry-run LSP edits are
        refused by the runtime gate. Code-intel/LSP read tools stay available.
    """

    EXECUTOR = "executor"
    EXPLORE = "explore"


#: Legacy role names -> the merged runtime mode. Kept in one place for old
#: run rows, presets, task templates and user hints.
ROLE_MIGRATION: dict[str, str] = {
    "general": FunctionalRole.EXECUTOR.value,
    "researcher": FunctionalRole.EXPLORE.value,
    "librarian": FunctionalRole.EXPLORE.value,
}


def migrate_role_name(raw: str | None) -> str | None:
    """Normalize a legacy role string to the merged name (unknown stays raw)."""
    if raw is None:
        return None
    value = str(raw).strip().lower()
    if not value:
        return None
    return ROLE_MIGRATION.get(value, value)


#: Roles a parent may spawn per runtime mode. EXECUTOR may delegate read-only
#: EXPLORE work or parallel EXECUTOR work; EXPLORE may only spawn EXPLORE.
SPAWN_ALLOWED_CHILD_ROLES: dict[FunctionalRole, frozenset[FunctionalRole]] = {
    FunctionalRole.EXECUTOR: frozenset({FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE}),
    FunctionalRole.EXPLORE: frozenset({FunctionalRole.EXPLORE}),
}
