"""Tool for spawning sub-agents, invoked by the LLM to delegate tasks."""

from typing import Any

from pydantic import BaseModel, Field
from langchain.tools import BaseTool
from langchain_core.tools.base import ArgsSchema

from ..spawn import spawn_subagent_direct
from ..spawn.plan import clamp_run_timeout_seconds
from ..spawn.privilege import check_spawn_permission, resolve_caller_session_key


class AttachmentSchema(BaseModel):
    """Schema for a single file attachment passed to a sub-agent."""

    name: str = Field(description="File name for the attachment.")
    content: str = Field(description="File content (text or base64 encoded).")
    encoding: str = Field(default="utf8", description="Content encoding: 'utf8' or 'base64'.")
    mount_path: str | None = Field(
        default=None, description="Optional subdirectory within the attachment area."
    )


class SessionsSpawnSchema(BaseModel):
    task: str = Field(
        description="The task description for the subagent to execute. Be detailed and specific."
    )
    task_name: str | None = Field(
        default=None, description="Optional stable alias for targeting this subagent later."
    )
    label: str | None = Field(
        default=None, description="Optional short display label for the subagent."
    )
    agent_id: str = Field(
        default="main", description="Target agent ID to spawn. Defaults to 'main'."
    )
    thinking: str | None = Field(default=None, description="Optional thinking level override.")
    cleanup: str = Field(
        default="delete",
        description="Cleanup policy: 'delete' (remove session after completion) or 'keep'.",
    )
    attachments: list[AttachmentSchema] | None = Field(
        default=None,
        description="Optional list of file attachments to pass to the subagent. "
        "Each attachment has name, content, encoding (utf8/base64), and optional mount_path.",
    )
    goal_max_turns: int | None = Field(
        default=None,
        description="Optional goal-loop turn budget override (including the first "
        "turn); defaults to the configured completion-judge budget.",
    )
    functional_role: str | None = Field(
        default=None,
        description="Functional specialization of the subagent worker. "
        "general=full access, researcher=read-only search, "
        "executor=write+run, reviewer=read-only audit, "
        "librarian=read-only external codebase retrieval. "
        "A specialized caller may spawn its own role; an executor may also spawn "
        "researcher and librarian children for read-only research before writing, "
        "and a researcher or librarian may spawn either research role. General "
        "and main are unrestricted. Omit to inherit the default role.",
    )
    extra_tools: list[str] | None = Field(
        default=None,
        description="Additional tool names to attach for this spawn only "
        "(deepagents per-task tool pattern).",
    )
    cwd: str | None = Field(
        default=None,
        description="Optional absolute working directory for the subagent. "
        "Omit to inherit the caller's project directory (the default).",
    )
    writable_dirs: list[str] | None = Field(
        default=None,
        description="Directories the subagent is allowed to WRITE to (project-relative "
        "or absolute). Write attempts outside these directories are rejected. "
        "Omit to inherit the caller's scope. A child may only narrow, never widen, "
        "the scope it inherited.",
    )
    isolation: bool = Field(
        default=False,
        description="Run the subagent in a private COPY of the project directory and "
        "merge its file changes back when it completes (conflicts are reported, never "
        "silently overwritten). Use when parallel subagents would edit overlapping "
        "files; requires a project directory to copy.",
    )
    run_timeout_seconds: float | None = Field(
        default=None,
        description="Wall-clock timeout for this subagent in seconds. "
        "Default 1800 (30 min), min 600, max 7200 (2 h). "
        "Values outside [600, 7200] are clamped to the nearest bound. "
        "Raise it for complex tasks (e.g. large codebase refactors); "
        "the minimum still covers short tasks.",
    )
    output_schema: dict | None = Field(
        default=None,
        description="Optional JSON Schema that constrains the subagent's final "
        "output. When provided, the subagent is forced to produce JSON matching "
        "this schema (through the model provider's native structured output, or a "
        "structured-output tool call where the provider lacks one). Use for tasks "
        "that must return machine-readable data (analysis reports, extraction "
        "results); omit for free-form text.",
    )


class SessionsSpawnTool(BaseTool):
    """LLM tool: spawn a sub-agent to execute a task; results are auto-delivered on completion."""

    name: str = "sessions_spawn"
    description: str = (
        "Spawn a subagent to execute a task. "
        "The subagent runs in the background and results will be delivered when it completes. "
        "Use for complex or time-consuming tasks that can run independently."
    )
    args_schema: ArgsSchema | None = SessionsSpawnSchema

    session_id: str = ""

    def _run(self, **kwargs) -> str:
        raise NotImplementedError("Use async version")

    async def _arun(self, **kwargs: Any) -> str:
        # The schema already validated and defaulted every field; a **kwargs
        # signature keeps this method from mirroring it field-for-field (L7).
        # Call-time privilege gate: a non-spawning caller (LEAF) must not spawn
        # even if a tool instance leaked into its toolset. Returns through the
        # tool's existing string contract instead of raising.
        allowed, reason = check_spawn_permission(self.session_id)
        if not allowed:
            return f"Subagent spawn denied: status=forbidden, error={reason}"

        # Build the requester session key from the current session_id. A nested
        # child passes its full ``agent:...:subagent:...`` key, so resolve
        # through the shared helper instead of prefixing unconditionally.
        requester_session_key = resolve_caller_session_key(self.session_id)

        # Flatten AttachmentSchema list to dict list for internal APIs
        attachments = kwargs.get("attachments")
        attach_dicts = None
        if attachments:
            attach_dicts = [
                {
                    "name": a.name,
                    "content": a.content,
                    "encoding": a.encoding,
                    "mount_path": a.mount_path,
                }
                for a in attachments
            ]

        result = await spawn_subagent_direct(
            task=kwargs["task"],
            requester_session_key=requester_session_key,
            agent_id=kwargs.get("agent_id", "main"),
            task_name=kwargs.get("task_name"),
            label=kwargs.get("label"),
            thinking=kwargs.get("thinking"),
            cleanup=kwargs.get("cleanup", "delete"),
            attachments=attach_dicts,
            cwd=kwargs.get("cwd"),
            expects_completion_message=True,
            goal_max_turns=kwargs.get("goal_max_turns"),
            functional_role_hint=kwargs.get("functional_role"),
            extra_tools=kwargs.get("extra_tools"),
            isolation=kwargs.get("isolation", False),
            writable_dirs=kwargs.get("writable_dirs"),
            run_timeout_seconds=clamp_run_timeout_seconds(kwargs.get("run_timeout_seconds")),
            output_schema=kwargs.get("output_schema"),
        )

        parts = [f"Subagent spawned: status={result.status}"]
        if result.run_id:
            parts.append(f"run_id={result.run_id}")
        if result.child_session_key:
            parts.append(f"session_key={result.child_session_key}")
        if result.task_name:
            parts.append(f"task_name={result.task_name}")
        if result.note:
            parts.append(result.note)
        if result.error:
            parts.append(f"error={result.error}")

        return ", ".join(parts)


def build_sessions_spawn_tool(session_id: str = "") -> BaseTool:
    """Build and return a sessions_spawn tool instance."""
    tool = SessionsSpawnTool(session_id=session_id)
    tool.handle_tool_error = True
    return tool
