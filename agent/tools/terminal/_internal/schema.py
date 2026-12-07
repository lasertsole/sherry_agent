"""The LLM-facing terminal schema (frozen by the schema-golden test)."""

from __future__ import annotations

import warnings
from typing import Any

from pydantic import BaseModel, Field, model_validator

from agent.tools.pub_base import SessionId
from .constants import TERMINAL_MAX_TIMEOUT, TERMINAL_TIMEOUT


class SafeShellInput(BaseModel):
    """The LLM-facing terminal schema.

    ``commands`` reproduces ``langchain_community``'s ``ShellInput`` verbatim —
    the field text and the ``str -> [str]`` before-validator, which the HITL
    layer relies on reading ``args.get("commands")`` — because the model sees
    this schema and that package is archived.
    ``tests/agent/tools/test_tool_schema_goldens.py`` freezes the surface.

    The validator keeps upstream's warning text on purpose: three test modules
    filter on it by that exact string, and the migration's bar is an unchanged
    surface.
    """

    commands: str | list[str] = Field(
        ..., description="List of shell commands to run. Deserialized using json.loads"
    )

    #: Runtime-injected; excluded from the model-facing schema.
    session_id: SessionId = ""

    @model_validator(mode="before")
    @classmethod
    def _validate_commands(cls, values: Any) -> Any:
        """Wrap a bare string into a one-element list (upstream semantics)."""
        if isinstance(values, dict):
            commands = values.get("commands")
            if not isinstance(commands, list):
                values["commands"] = [commands]
            warnings.warn("The shell tool has no safeguards by default. Use at your own risk.")
        return values

    run_in_background: bool = Field(
        default=False,
        description=(
            "Run the command in the background and return immediately with a task id "
            "(the process keeps running; its output is captured to a file). Use "
            "terminal_bg(action='list') to see this session's tasks, "
            "terminal_bg(action='output', task_id=...) to read one's output, and "
            "terminal_bg(action='kill', task_id=...) to stop ONE task's process tree "
            "(the current turn and the session's other tasks keep running). "
            "You are notified when it exits. Good for servers, "
            "watchers, and anything longer than the timeout."
        ),
    )
    timeout: int | None = Field(
        default=None,
        description=(
            "Optional max execution time in seconds. "
            f"Defaults to {TERMINAL_TIMEOUT}s, max {TERMINAL_MAX_TIMEOUT}s. "
            "Use a longer value for compilation, installation, or long builds."
        ),
    )
