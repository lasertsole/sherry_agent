"""HITL shared types, enums, constants, and configuration.

Defines the core data model for the Human-in-the-Loop middleware:
- :class:`ApprovalMode` / :class:`ApprovalDecision` — approval strategy & result
- :class:`ApprovalResult` — pipeline output with ``blocked`` convenience property
- :class:`WriteTarget` / :class:`TriageStatus` / :class:`SmartApprovalResult` — gate enums
- :class:`HITLConfig` — single-source-of-truth configuration dataclass
- LangChain/LangGraph type stubs — graceful degradation when imports fail
- :func:`interrupt` — thin wrapper around ``langgraph.types.interrupt``
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, override as override

from config.features import HITL_DEFAULTS
from runtime.session.state_keys import StateKey

# Session-scoped bypass-all flag in state_register_mem (cleared with the
# session) — distinct from the persistent external-path YOLO in
# state_register_db (see agent/tools/pub_base/path_utils.py).
SESSION_YOLO_KEY = StateKey.HITL_SESSION_YOLO
#: Session-scoped STRICT flag: every command asks, and the file-mutation tools
#: ask on every call instead of once. Mutually exclusive with the YOLO flag.
SESSION_CONFIRM_ALL_KEY = StateKey.HITL_SESSION_CONFIRM_ALL
HITL_PERMANENT_KEY = StateKey.HITL_PERMANENT
HITL_SESSION_APPROVED_KEY = StateKey.HITL_SESSION_APPROVED
HITL_TURN_INTERRUPTED_KEY = StateKey.HITL_TURN_INTERRUPTED
HITL_CONFIRMED_TOOLS_KEY = StateKey.HITL_CONFIRMED_TOOLS

BLOCKED_MESSAGE = (
    "The user has NOT consented to this action. "
    "Do NOT retry this command, do NOT rephrase it, "
    "and do NOT attempt the same outcome via a different command."
)


class ApprovalMode(StrEnum):
    """Approval strategy for the HITL pipeline.

    - ``SMART``: Use an LLM to auto-approve/deny before escalating to human.
    - ``MANUAL``: Always escalate to human for dangerous commands.
    - ``OFF``: Bypass all approval gates (equivalent to YOLO mode).
    """

    SMART = "smart"
    MANUAL = "manual"
    OFF = "off"


class ApprovalDecision(StrEnum):
    """Decision type returned after a command is approved or denied.

    - ``ONCE``: Single-use approval — next invocation re-evaluates.
    - ``SESSION``: Approved for the remainder of the session (stored in state).
    - ``ALWAYS``: Added to permanent allowlist (persistent across sessions).
    - ``DENY``: Rejected — the command must not be retried.
    """

    ONCE = "once"
    SESSION = "session"
    ALWAYS = "always"
    DENY = "deny"


@dataclass
class ApprovalResult:
    """Result of a command/tool approval check.

    Attributes:
        approved: Whether the action is allowed to proceed.
        decision: The specific :class:`ApprovalDecision` if one was made.
        reason: Human-readable explanation of the result.
        pattern_key: Matched pattern identifier (for allowlist tracking).
    """

    approved: bool
    decision: ApprovalDecision | None = None
    reason: str = ""
    pattern_key: str = ""
    #: True for PROMPT_USER findings (e.g. suspicious shell constructs) that a
    #: SMART LLM verdict must never auto-approve.
    requires_user: bool = False

    @property
    def blocked(self) -> bool:
        """Convenience: ``True`` when ``approved`` is ``False``."""
        return not self.approved


class WriteTarget(StrEnum):
    """Target for write-approval staging.

    - ``MEMORY``: Memory write (user profile / long-term storage).
    - ``SKILLS``: Skill definition write.
    """

    MEMORY = "memory"
    SKILLS = "skills"


class TriageStatus(StrEnum):
    """Status for the Kanban triage workflow.

    - ``TODO`` / ``IN_PROGRESS`` / ``BLOCKED`` / ``DONE``: Standard task lifecycle.
    - ``TRIAGE``: Escalated to a human decision-maker after exceeding recurrence limit.
    """

    TODO = "todo"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    TRIAGE = "triage"
    DONE = "done"


BLOCK_RECURRENCE_LIMIT = 3

# First-call confirmation gate defaults live in the feature config
# (``HITL_DEFAULTS``) so an operator tunes the guarded tool list in one place.
FIRST_CALL_CONFIRMATION_ENABLED: bool = HITL_DEFAULTS["first_call_confirmation_enabled"]
FIRST_CALL_CONFIRMATION_TOOLS: tuple[str, ...] = HITL_DEFAULTS["first_call_confirmation_tools"]


class SmartApprovalResult(StrEnum):
    """Result of a smart-approval LLM assessment.

    - ``APPROVE``: LLM deemed the command safe.
    - ``DENY``: LLM deemed the command dangerous.
    - ``ESCALATE``: LLM uncertain — escalate to human.
    """

    APPROVE = "approve"
    DENY = "deny"
    ESCALATE = "escalate"


# Lazy langchain/langgraph imports — may fail due to version mismatches.
# Stubs are provided so the module loads even without them.
try:
    from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
    from langchain.agents.middleware.human_in_the_loop import (
        Action,
        ActionRequest,
        ApproveDecision,
        Decision,
        DecisionType,
        EditDecision,
        HITLRequest,
        HITLResponse,
        InterruptOnConfig,
        RejectDecision,
        ReviewConfig,
    )
    from langchain_core.messages import AIMessage, ToolMessage
    from langgraph.prebuilt.tool_node import ToolCallRequest
    from langgraph.runtime import Runtime
    from langgraph.types import interrupt as _lg_interrupt

    LANGCHAIN_AVAILABLE = True
except ImportError:
    LANGCHAIN_AVAILABLE = False
    AIMessage = None
    ToolMessage = None
    ToolCallRequest = None
    Runtime = None
    _lg_interrupt = None
    AgentMiddleware = object
    AgentState = dict
    Action = None
    ActionRequest = None
    ApproveDecision = None
    Decision = None
    DecisionType = None
    EditDecision = None
    HITLRequest = None
    HITLResponse = None
    # ``InterruptOnConfig`` is intentionally NOT stubbed: it is used as a type
    # in this module (``HITLConfig.interrupted_tools``), and a None rebinding
    # would make that annotation statically invalid.
    RejectDecision = None
    ReviewConfig = None

    class _AgentMiddlewareStub:
        pass

    def _fallback_hook_config(*, can_jump_to: list[str] | None = None):
        def _decorator(func):
            if can_jump_to is not None:
                func.__can_jump_to__ = can_jump_to  # type: ignore[attr-defined]
            return func

        return _decorator

    hook_config = _fallback_hook_config  # pyright: ignore[reportAssignmentType]

    AgentMiddleware = _AgentMiddlewareStub


def interrupt(value):
    """Wrapper for ``langgraph.types.interrupt``, gracefully degrades.

    Args:
        value: The :class:`HITLRequest` to send to the human.

    Returns:
        The :class:`HITLResponse` from the human.

    Raises:
        RuntimeError: If ``langgraph`` is not installed or ``interrupt`` is unavailable.
    """
    if _lg_interrupt is not None:
        return _lg_interrupt(value)
    raise RuntimeError("langgraph interrupt() not available — no human-in-the-loop transport")


@dataclass
class HITLConfig:
    """Single-source-of-truth configuration for the Human-in-the-Loop middleware.

    Attributes:
        mode: Approval strategy (smart / manual / off).
        timeout: Default timeout in seconds for approval interrupts.
        deny_rules: Glob-style patterns for unconditional denial.
        yolo_mode: Bypass all approval when ``True``.
        write_approval_memory: Stage memory writes for human approval.
        write_approval_skills: Stage skill writes for human approval.
        clarify_timeout: Timeout for clarify() interrupts.
        kanban_recurrence_limit: Failure count before escalation to triage.
        mcp_reload_confirm: Require human consent for MCP server reload.
        destructive_slash_confirm: Require confirmation for destructive slash commands.
        smart_approval_llm: Optional LLM instance for smart command assessment.
        interrupted_tools: Mapping of tool_name → config for interrupt-on-use.
        description_prefix: Prefix for auto-generated interrupt descriptions.
        first_call_confirmation_enabled: Optional ask-once reminder for the
            listed tools under auto_edit (off by default: auto_edit never asks
            for a file change). The confirm_all access mode asks on every
            change regardless of this flag.
        first_call_confirmation_tools: Tool names covered by that gate.
    """

    mode: ApprovalMode = ApprovalMode.SMART
    timeout: int = 60
    deny_rules: list[str] = field(default_factory=list)
    yolo_mode: bool = False
    write_approval_memory: bool = False
    write_approval_skills: bool = False
    clarify_timeout: int = 3600
    kanban_recurrence_limit: int = BLOCK_RECURRENCE_LIMIT
    mcp_reload_confirm: bool = True
    destructive_slash_confirm: bool = True
    smart_approval_llm: Any | None = None
    interrupted_tools: dict[str, bool | InterruptOnConfig] = field(default_factory=dict)
    description_prefix: str = "Action requires human approval"
    first_call_confirmation_enabled: bool = FIRST_CALL_CONFIRMATION_ENABLED
    first_call_confirmation_tools: tuple[str, ...] = FIRST_CALL_CONFIRMATION_TOOLS
