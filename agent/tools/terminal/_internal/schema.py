"""The LLM-facing terminal schema (frozen by the schema-golden test)."""

from __future__ import annotations

import warnings
from typing import Any

from pydantic import BaseModel, Field, model_validator

from agent.tools.pub_base import SessionId
from .constants import TERMINAL_MAX_TIMEOUT, TERMINAL_TIMEOUT


class SafeShellInput(BaseModel):
    """The LLM-facing terminal schema.

    ``commands`` keeps ``langchain_community``'s ``ShellInput`` field text and
    its ``str -> [str]`` normalization — the HITL layer reads
    ``args.get("commands")`` — because the model sees this schema and that
    package is archived. One deliberate divergence: a missing value is no
    longer wrapped as ``[None]`` (upstream did, producing two opaque union
    errors), and a ``command`` key is accepted as an alias.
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
        """Normalize the command payload: ``command`` alias + ``str -> [str]``.

        Upstream's validator wrapped ANY non-list value, so a missing field
        became ``[None]`` and the model saw two union-variant errors at once
        (``commands.str`` / ``commands.list[str]``) with no mention that
        ``commands`` was simply absent — and a ``command`` key (the common
        shell-tool spelling) was silently dropped. Strings are still normalized
        to a one-element list; an absent/None value is left to pydantic's own
        ``Field required`` / type error, which names the field.
        """
        if isinstance(values, dict):
            if "commands" not in values and "command" in values:
                values["commands"] = values.pop("command")
            if isinstance(values.get("commands"), str):
                values["commands"] = [values["commands"]]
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
    network_access: bool = Field(
        default=False,
        description=(
            "Request network access for this command. Under SANDBOX_NETWORK=ask or "
            "inherit this requires main-session human approval; deny rejects the "
            "request and allow makes it redundant."
        ),
    )
    extra_writable_roots: list[str] = Field(
        default_factory=list,
        description=(
            "Optional extra absolute directories to make writable for THIS call only "
            "(max 3; requires main-session human approval; never persisted)."
        ),
    )
