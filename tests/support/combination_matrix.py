"""Shared field list for the 2-way configuration combination matrix.

The registry file and the parametrized tests must agree on the same eight
fields; keeping the field definitions here avoids a silent drift where a test
param disappears but the registry still demands it.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Any

from config.features import (
    CONTEXT_GUARD,
    HITL_DEFAULTS,
    PLAN_MODE,
    SUBAGENT_INFRA,
    SUMMARIZATION,
    TASKFLOW_INFRA,
    TOOL_GUARDRAILS,
)


@dataclass(frozen=True)
class ConfigField:
    """One 2-level config field in the pairwise matrix."""

    name: str
    registry: dict[str, Any]
    key: str
    default: Any
    alternative: Any

    def read(self) -> Any:
        """Read the value from the live registry (the consumer's view)."""
        return self.registry[self.key]


FIELDS: tuple[ConfigField, ...] = (
    ConfigField(
        "TASKFLOW_INFRA.auto_dispatch_initial_ready",
        TASKFLOW_INFRA,
        "auto_dispatch_initial_ready",
        True,
        False,
    ),
    ConfigField(
        "TASKFLOW_INFRA.auto_kill_on_detach",
        TASKFLOW_INFRA,
        "auto_kill_on_detach",
        True,
        False,
    ),
    ConfigField(
        "SUBAGENT_INFRA.registry_max_retained_runs",
        SUBAGENT_INFRA,
        "registry_max_retained_runs",
        2000,
        1,
    ),
    ConfigField(
        "SUMMARIZATION.archive_threshold",
        SUMMARIZATION,
        "archive_threshold",
        8_000,
        1_000,
    ),
    ConfigField(
        "CONTEXT_GUARD.output_cut_ratio",
        CONTEXT_GUARD,
        "output_cut_ratio",
        0.20,
        0.05,
    ),
    ConfigField("PLAN_MODE.enabled", PLAN_MODE, "enabled", True, False),
    ConfigField(
        "HITL_DEFAULTS.first_call_confirmation_enabled",
        HITL_DEFAULTS,
        "first_call_confirmation_enabled",
        False,
        True,
    ),
    ConfigField(
        "TOOL_GUARDRAILS.hard_stop_enabled",
        TOOL_GUARDRAILS,
        "hard_stop_enabled",
        False,
        True,
    ),
)


def pairs() -> tuple[tuple[ConfigField, ConfigField], ...]:
    """Return all 28 unordered field pairs."""
    return tuple(combinations(FIELDS, 2))


def config_cell_id(left: ConfigField, right: ConfigField) -> str:
    """Return the registry/test cell id for one field pair."""
    return f"config.{left.name}+{right.name}"
