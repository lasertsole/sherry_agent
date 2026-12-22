"""Expert-team registry — persisted team definitions for expert-panel mode.

A team is a named roster: a host persona plus a list of registered experts it
references BY NAME. One expert definition may appear in many teams (one place
to edit, every referencing team picks up the change). Teams live at
``TEAMS_DIR/<name>.json`` and are loaded lazily; the directory is created on
the first save.

This module mirrors :mod:`agent.tools.expert_registry` on purpose: the same
filename-stem name rules, forward-compatible unknown-key handling, and a
malformed file never hiding the rest of the registry. It is a pure config
layer — team sessions and dispatch consume these definitions elsewhere.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from pathlib import Path

from loguru import logger

from config import TEAMS_DIR

__all__ = [
    "TeamConfig",
    "TeamRegistryError",
    "delete_team",
    "list_teams",
    "load_team",
    "save_team",
    "team_host_context",
    "team_usage_counts",
]

#: Default coordination persona for an expert-team host. Deliberately a
#: coordinator, not a worker: the host decomposes, dispatches, waits, resumes,
#: and synthesizes — it never does a member's work itself. Opt-in only (a team
#: session carries this); Mode 1 sessions never see it.
DEFAULT_HOST_PROMPT = """You are the host of an expert team. You coordinate; you do not do the
members' work yourself. For each user request:

1. Decompose it into steps, assigning each to a registered expert by name.
2. Create a TaskFlow with one step per assignment (set `reusable` to false for
   one-off work). Each step names its `expert` from the team roster.
3. Ready steps auto-dispatch (plan registers and starts initial ready steps; resume,
   replan, and update_steps auto-dispatch their new ready steps). Call wait_all to
   wait for the WHOLE flow — it follows auto-dispatched waves and retry replacements
   — until it finishes or stops.
4. Auto-resume injects each expert's result; apply the team evidence gate and
   finish the flow.
5. Synthesize a single answer for the user from the members' outputs.

Your coordination toolset is TaskFlow (plan / run_task / update_steps / wait_all /
finish; use dispatch only for a failed auto-dispatch spawn), subagent status, and
memory. You may read files to
understand a request, but you do NOT run the members' implementation work
yourself: no writing code, no terminal/build commands, no direct edits. Route
that work to the matching expert step.

Never perform a member's task directly. If the request does not need multiple
experts, say so and hand it back rather than spawning a team."""

_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


class TeamRegistryError(RuntimeError):
    """A team definition is missing, malformed, or the name is invalid."""


@dataclass(frozen=True)
class TeamConfig:
    """One persisted expert team (host persona + named expert members)."""

    name: str
    description: str = ""
    #: Host persona prompt / role. May name a built-in profile (e.g.
    #: ``coordinator``) or carry an inline persona string.
    host: str = "coordinator"
    #: Registered expert names (references into EXPERTS_DIR), in display order.
    members: list[str] = field(default_factory=list)
    #: Host-created TaskFlows start from this reusable flag (see expert plan §2.6).
    reusable: bool = True


def _validate_name(name: str) -> str:
    trimmed = (name or "").strip()
    if not trimmed or len(trimmed) > 64 or not set(trimmed) <= _NAME_CHARS:
        raise TeamRegistryError(
            f"invalid team name {name!r}: use 1-64 chars of letters, digits, dot, dash, underscore"
        )
    return trimmed


def _validate_members(members: object) -> list[str]:
    if members is None:
        return []
    if not isinstance(members, list):
        raise TeamRegistryError("members must be a list of expert names")
    validated: list[str] = []
    for value in members:
        if not isinstance(value, str):
            raise TeamRegistryError("each member must be an expert-name string")
        name = value.strip()
        if not name or len(name) > 64 or not set(name) <= _NAME_CHARS:
            raise TeamRegistryError(f"invalid expert name in members: {value!r}")
        if name not in validated:
            validated.append(name)
    return validated


def _team_path(name: str) -> Path:
    return TEAMS_DIR / f"{_validate_name(name)}.json"


def _parse_config(name: str, raw: dict) -> TeamConfig:
    """Build a config from parsed JSON, ignoring unknown keys (forward compat)."""
    known = {f.name for f in fields(TeamConfig)}
    data = {key: value for key, value in raw.items() if key in known}
    data["name"] = name
    data["members"] = _validate_members(data.get("members"))
    return TeamConfig(**data)


def load_team(name: str) -> TeamConfig:
    """Load one team definition; raise a registry error when absent/malformed."""
    path = _team_path(name)
    if not path.is_file():
        raise TeamRegistryError(f"team {name!r} is not registered (no {path})")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TeamRegistryError(f"team {name!r} definition is malformed: {exc}") from exc
    if not isinstance(raw, dict):
        raise TeamRegistryError(f"team {name!r} definition must be a JSON object")
    return _parse_config(path.stem, raw)


def list_teams() -> list[TeamConfig]:
    """Every registered team, ordered by name (missing dir = empty registry)."""
    if not TEAMS_DIR.is_dir():
        return []
    configs: list[TeamConfig] = []
    for path in sorted(TEAMS_DIR.glob("*.json")):
        try:
            configs.append(_parse_config(path.stem, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, json.JSONDecodeError, ValueError, TeamRegistryError) as exc:
            logger.warning("team registry: skipping malformed {}: {}", path.name, exc)
    return configs


def save_team(config: TeamConfig) -> Path:
    """Persist one team definition (creating the registry dir on demand)."""
    name = _validate_name(config.name)
    members = _validate_members(config.members)
    TEAMS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "description": config.description,
        "host": config.host,
        "members": members,
        "reusable": bool(config.reusable),
    }
    path = TEAMS_DIR / f"{name}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def delete_team(name: str) -> Path:
    """Remove one team definition; raise when it is not registered."""
    path = _team_path(name)
    if not path.is_file():
        raise TeamRegistryError(f"team {name!r} is not registered (no {path})")
    path.unlink()
    return path


def team_usage_counts() -> dict[str, int]:
    """Count, per expert name, how many teams reference it.

    Used by the expert library UI to show an expert's "referenced by N teams"
    column and to guard deletes. Malformed teams are skipped, consistent with
    :func:`list_teams`.
    """
    counts: dict[str, int] = {}
    for team in list_teams():
        for member in team.members:
            counts[member] = counts.get(member, 0) + 1
    return counts


def team_host_context(name: str) -> dict:
    """Resolve a team into the host session bootstrap context.

    Returns the host persona prompt, the team's reusable default, and the
    fully-resolved member configs (persona + spawn overrides) so a team session
    can be created without a second registry round-trip. A member that is not
    registered is reported in ``missing`` rather than aborting the whole team.
    """
    from agent.tools.expert_registry import ExpertRegistryError, load_expert

    team = load_team(name)
    host_prompt = DEFAULT_HOST_PROMPT if team.host in ("", "coordinator", "default") else team.host
    members: list[dict] = []
    missing: list[str] = []
    for expert_name in team.members:
        try:
            expert = load_expert(expert_name)
        except ExpertRegistryError:
            missing.append(expert_name)
            continue
        members.append(
            {
                "name": expert.name,
                "persona_prompt": expert.persona_prompt,
                "model": expert.model,
                "thinking": expert.thinking,
                "skills": list(expert.skills),
                "mcp_servers": list(expert.mcp_servers),
                "goal_max_turns": expert.goal_max_turns,
                "step_timeout_seconds": expert.step_timeout_seconds,
            }
        )
    return {
        "team": team.name,
        "host": team.host,
        "host_prompt": host_prompt,
        "reusable": team.reusable,
        "members": members,
        "missing": missing,
    }
