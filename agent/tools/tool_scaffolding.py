"""Tool scaffolding protection — required-tool enforcement.

Mirrors ``agent/middlewares/scaffolding.py`` (required-middleware enforcement)
for the tool layer. The two chains each get a minimum tool baseline derived
from a single declarative spec table:

* ``MAIN_REQUIRED_TOOLS`` — the safety / capability baseline for the main
  agent's ``build_main_tools()`` output.
* ``CHILD_REQUIRED_TOOLS`` — the role-agnostic baseline for a child agent's
  assembled tool face (after ``apply_tool_policy`` and role-gated injections).

Identity is the ``tool.name`` string (not a class or builder object): tools are
rebuilt on each ``build_main_tools()`` call, and the existing allow/deny/scope
policy already uses ``tool.name`` as the canonical key. A single builder can
produce several tools (e.g. ``build_taskflow_tools`` produces ``taskflow`` and
``taskflow_inspect``), so the spec granularity is the tool name.

``validate_required_tools()`` is called at both assembly points, immediately
before ``create_agent(...)``, so an accidentally dropped required tool fails
the build instead of shipping a silently weakened agent. It is a startup-time
assertion only — it never runs on the per-turn / per-call hot path.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from loguru import logger

MAIN = "main"
CHILD = "child"
_BOTH = frozenset({MAIN, CHILD})


@dataclass(frozen=True)
class ToolSpec:
    """One row of the required-tool table."""

    name: str
    required_in: frozenset[str] = frozenset()
    rationale: str = ""


# Required-tool table. Every entry here is a tool name that must survive build
# for the listed chains. ``taskflow`` is main_only and deliberately absent from
# CHILD; code_intel/lsp/ast_grep/ptc are role-gated child injections and stay
# outside this static baseline.
REQUIRED_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "memory",
        required_in=frozenset({MAIN}),
        rationale="long-term memory is a core main-agent capability",
    ),
    ToolSpec("taskflow", required_in=frozenset({MAIN}), rationale="task orchestration engine"),
    ToolSpec(
        "todo",
        required_in=frozenset({MAIN}),
        rationale="session-level planning and progress tracking",
    ),
    ToolSpec(
        "compact_now",
        required_in=frozenset({MAIN}),
        rationale="main agent must be able to compress context proactively",
    ),
    ToolSpec("read_file", required_in=_BOTH, rationale="basic file reading"),
    ToolSpec(
        "search_files", required_in=frozenset({MAIN}), rationale="basic file discovery and search"
    ),
)

MAIN_REQUIRED_TOOLS: frozenset[str] = frozenset(
    s.name for s in REQUIRED_TOOL_SPECS if MAIN in s.required_in
)
CHILD_REQUIRED_TOOLS: frozenset[str] = frozenset(
    s.name for s in REQUIRED_TOOL_SPECS if CHILD in s.required_in
)


class ToolScaffoldingViolationError(RuntimeError):
    """Raised when a required tool is missing from an assembled tool list."""


def _validate_spec_table() -> None:
    """Check import-time invariants: unique names and a rationale per required row."""
    seen: set[str] = set()
    for spec in REQUIRED_TOOL_SPECS:
        if spec.name in seen:
            raise RuntimeError(f"Duplicate ToolSpec name: {spec.name}")
        seen.add(spec.name)
        if spec.required_in and not spec.rationale:
            raise RuntimeError(f"ToolSpec {spec.name} is required but lacks rationale")
    if not MAIN_REQUIRED_TOOLS or not CHILD_REQUIRED_TOOLS:
        raise RuntimeError("Tool scaffolding must define required tools for both chains")


_validate_spec_table()


def validate_required_tools(
    tools: Sequence[Any],
    *,
    chain: str,
    required: frozenset[str],
) -> None:
    """Validate that every required tool name is present in an assembled list.

    Args:
        tools: The ``tools=`` argument passed to ``create_agent``.
        chain: ``"main"`` or ``"subagent"`` — for the error message only.
        required: ``MAIN_REQUIRED_TOOLS`` or ``CHILD_REQUIRED_TOOLS``.

    Raises:
        ToolScaffoldingViolationError: If the list is empty or any required
            tool is missing.
    """
    if not tools:
        raise ToolScaffoldingViolationError(
            f"Tool list is empty for {chain} agent chain — "
            f"required tool scaffolding cannot be validated."
        )

    actual = {getattr(tool, "name", str(tool)) for tool in tools}
    missing = required - actual
    if missing:
        specs = {spec.name: spec for spec in REQUIRED_TOOL_SPECS}
        reasons = "\n".join(
            f"  {name}: {specs[name].rationale}" for name in sorted(missing) if name in specs
        )
        raise ToolScaffoldingViolationError(
            f"Required tool scaffolding violated for {chain} agent chain.\n"
            f"  Missing: {sorted(missing)}\n{reasons}\n"
            f"  These tools are safety-critical and cannot be omitted.\n"
            f"  If intentional, update REQUIRED_TOOL_SPECS in "
            f"agent/tools/tool_scaffolding.py."
        )

    logger.debug(
        "Tool scaffolding validated for {} chain: {} required, {} actual",
        chain,
        len(required),
        len(tools),
    )


__all__ = [
    "CHILD",
    "CHILD_REQUIRED_TOOLS",
    "MAIN",
    "MAIN_REQUIRED_TOOLS",
    "REQUIRED_TOOL_SPECS",
    "ToolScaffoldingViolationError",
    "ToolSpec",
    "validate_required_tools",
]
