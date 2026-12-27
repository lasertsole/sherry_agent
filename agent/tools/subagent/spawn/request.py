"""The immutable request object a subagent spawn is built from.

The audit (2026-11-09 H4) replaced ``spawn_subagent_direct``'s 22-parameter
signature with :class:`SpawnRequest`: one frozen dataclass owns the fields and
their defaults, and the orchestration receives it as a single argument.

``spawn_subagent_direct`` still accepts keyword arguments through
:meth:`SpawnRequest.from_legacy` — dozens of existing call sites, tests and
scripts use that shape, and a hard cutover would be a compatibility break with
no functional gain. New callers should construct the request directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Literal

__all__ = ["SpawnRequest"]


@dataclass(frozen=True)
class SpawnRequest:
    """Everything one subagent spawn needs, with the historical defaults.

    Field defaults are byte-for-byte the old function-signature defaults; the
    spawn phase code binds them to locals and never mutates the request.
    """

    task: str
    requester_session_key: str
    agent_id: str = "main"
    task_name: str | None = None
    label: str | None = None
    thinking: str | None = None
    cleanup: Literal["delete", "keep"] = "delete"
    attachments: list[dict] | None = None
    cwd: str | None = None
    completion_owner_key: str | None = None
    expects_completion_message: bool = True
    run_timeout_seconds: float | None = None
    output_schema: dict | None = None
    model: str | None = None
    launch_fingerprint: str | None = None
    goal_max_turns: int | None = None
    functional_role_hint: str | None = None
    extra_tools: list[str] | None = None
    #: Per-expert domain persona appended to the child system prompt (expert
    #: panel / meeting modes carry it from the expert registry).
    persona_prompt: str | None = None
    #: Expert's skill whitelist — the dispatch path merges it into the step's
    #: ``skills`` (SKILL.md prepend); carried here for spawn diagnostics.
    skills_whitelist: list[str] | None = None
    isolation: bool = False
    flow_id: str | None = None
    step_id: str | None = None
    #: High-risk keyword approval carried into the child: after a human approves
    #: a child's ``[NEEDS_APPROVAL]`` bubble, the replacement spawn receives
    #: ``{"keyword": ..., "tool": ..., "args_hash"?: ...}`` and its ToolGuardrails
    #: lets that keyword through (per-spawn, never a permanent allow).
    approval_context: dict | None = None
    #: Task-level facts from the owning TaskFlow's ``environment`` (WorkMode
    #: stage 5). Injected into the child system prompt as a Task Environment
    #: block; credential refs are kept as references, never resolved here.
    environment: dict | None = None
    #: Expert whose private skill tree this child may read/write. Stamped on
    #: the child session register so skill tools see builtin + private skills.
    expert_id: str | None = None
    #: Per-expert runtime overrides (None = keep the role/global defaults).
    iteration_budget: int | None = None
    max_output_tokens_override: int | None = None
    context_window_override: int | None = None
    #: Directories this child may write (relative to the project root or
    #: absolute). Frozen onto the run record at spawn; empty = inherit the
    #: requester's scope (backward compat). Writes outside are rejected before
    #: they reach the filesystem. A descendant may only narrow this set.
    writable_dirs: list[str] = field(default_factory=list)
    #: Linear-chain reuse: continue on an existing child session (same checkpoint
    #: thread, new run) instead of minting a new uuid session key.
    existing_session_key: str | None = None
    #: Fork the parent child's checkpoint into this new child thread at spawn
    #: (branch point of a TaskFlow linear chain).
    fork_from_session_key: str | None = None
    #: TaskFlow chain metadata stamped on the run record for cleanup/evidence.
    chain_id: str | None = None
    chain_position: str | None = None
    #: Board queue binding (optional; inherited from the requester run when omitted).
    board_id: str | None = None
    board_task_id: str | None = None

    @classmethod
    def from_legacy(cls, **kwargs: Any) -> SpawnRequest:
        """Build a request from the historical keyword-argument call shape.

        Unknown names raise ``TypeError`` (mirroring the old signature) so a
        typo or a removed field fails loudly instead of being silently dropped.
        """
        known = {field.name for field in fields(cls)}
        unknown = sorted(set(kwargs) - known)
        if unknown:
            raise TypeError(
                "spawn_subagent_direct() got unexpected keyword argument(s): " + ", ".join(unknown)
            )
        return cls(**kwargs)

    def as_kwargs(self) -> dict[str, Any]:
        """The field dict (for diagnostics and compatibility helpers)."""
        return {field.name: getattr(self, field.name) for field in fields(self)}
