"""Strategy handlers for the ``after_model`` tool-approval routing.

Each :class:`ToolApprovalHandler` owns one tool-type branch of
``HumanInTheLoop.after_model`` (terminal command approval, python_repl
sandbox-bypass, memory-write gating, ``interrupt_on`` config tools,
plugin-escalated approval). The :class:`ApprovalHandlerRegistry` walks
them in registration order; a handler that consumes the tool call stops
the walk, a handler returning ``False`` falls through to the remaining
handlers (matching the original if-chain fall-through semantics).
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from collections.abc import Sequence

from langchain_core.messages import ToolCall, ToolMessage
from langgraph.errors import GraphInterrupt
from loguru import logger

from runtime import StateKey

from agent.tools.pub_base.sandbox import (
    NetworkPolicy,
    SandboxPolicy,
    args_approval_digest,
    read_network_policy,
    read_policy,
    record_sandbox_approval,
    tool_command_text,
    validate_extra_writable_roots,
)

from .approval import is_confirm_all_mode, is_yolo_mode, set_session_yolo
from .approval_scope import NO_OPERATOR_MESSAGE
from .approval_store import ApprovalVerdict
from .detection import detect_clawhub_command, detect_dangerous_command
from .interrupts import freeze_heartbeat, unfreeze_heartbeat
from .types import (
    HITL_CONFIRMED_TOOLS_KEY,
    ApprovalDecision,
    ApprovalMode,
    ApprovalResult,
    SmartApprovalResult,
    WriteTarget,
    BLOCKED_MESSAGE,
    AgentState,
    Runtime,
    ActionRequest,
    ReviewConfig,
    HITLRequest,
    InterruptOnConfig,
    interrupt,
)

if TYPE_CHECKING:
    from .core import HumanInTheLoop


def _deny_content(reason: str) -> str:
    reason = reason.strip()
    if reason and not reason.endswith("."):
        reason = f"{reason}."
    return f"{reason} {BLOCKED_MESSAGE}".strip()


def _auto_deny_content() -> str:
    return f"{NO_OPERATOR_MESSAGE} {BLOCKED_MESSAGE}"


def _sandbox_grant_interrupt(
    ctx: ApprovalContext,
    tool_call: ToolCall,
    tool_name: str,
    description: str,
) -> tuple[bool, str]:
    """Ask the operator for a one-call sandbox grant (network / extra roots).

    Returns ``(approved, deny_content)``.  ``GraphInterrupt`` is re-raised so
    LangGraph persists the pending interrupt; any other failure fails closed.
    """
    if ctx.mw._turn_operator(ctx.state) is None:
        return False, _auto_deny_content()
    action_request = ActionRequest(
        name=tool_name,
        args=tool_call.get("args", {}),
        description=description,
    )
    review_config = ReviewConfig(
        action_name=tool_name,
        allowed_decisions=["approve", "reject"],
    )
    try:
        freeze_heartbeat(ctx.session_id)
        response = interrupt(
            HITLRequest(
                action_requests=[action_request],
                review_configs=[review_config],
            )
        )
        unfreeze_heartbeat(ctx.session_id)
        decisions = response.get("decisions", [])
        decision_type = decisions[0]["type"] if decisions else ""
        if decision_type == "approve":
            return True, ""
        message = (
            (decisions[0].get("message") or "Rejected by user") if decisions else "No decision"
        )
        return False, f"User denied: {message}. {BLOCKED_MESSAGE}"
    except GraphInterrupt:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed on approval failure
        logger.error(
            "HITL sandbox grant interrupt failed; tool={} blocked: {}",
            tool_name,
            exc,
        )
        return False, f"Approval interrupt failed. {BLOCKED_MESSAGE}"


def _raw_extra_roots(args: dict[str, Any]) -> list[str]:
    raw = args.get("extra_writable_roots") or []
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(entry).strip() for entry in raw if str(entry).strip()]


@dataclass
class ApprovalOutcome:
    """Collects the after_model routing result for the current model turn."""

    revised_tool_calls: list[ToolCall] = field(default_factory=list)
    artificial_tool_messages: list[ToolMessage] = field(default_factory=list)

    def approve(self, tool_call: ToolCall) -> None:
        self.revised_tool_calls.append(tool_call)

    def deny(self, tool_call: ToolCall, tool_name: str, content: str) -> None:
        self.artificial_tool_messages.append(
            ToolMessage(
                content=content,
                name=tool_name,
                tool_call_id=tool_call["id"],
                status="error",
            )
        )


@dataclass
class ApprovalContext:
    """Everything a :class:`ToolApprovalHandler` needs to route one tool call."""

    mw: HumanInTheLoop
    state: AgentState
    runtime: Runtime
    session_id: str
    outcome: ApprovalOutcome


class ToolApprovalHandler(ABC):
    """Strategy for one tool-type branch of the after_model approval route."""

    @abstractmethod
    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool: ...

    @abstractmethod
    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        """Route the tool call.

        Returns ``True`` when the call is fully handled (no further
        handlers run); ``False`` falls through to the remaining handlers.
        """
        ...


class NetworkAccessApprovalHandler(ToolApprovalHandler):
    """Per-call ``network_access`` request: ask the operator when policy needs it."""

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        if tool_call.get("name", "") not in ("terminal", "python_repl"):
            return False
        return bool(tool_call.get("args", {}).get("network_access"))

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        tool_name: str = tool_call.get("name", "")
        args: dict[str, Any] = tool_call.get("args", {})
        if read_policy() is SandboxPolicy.OFF:
            return False
        net = read_network_policy()
        if net is NetworkPolicy.ALLOW:
            return False
        if net is NetworkPolicy.DENY:
            ctx.outcome.deny(
                tool_call,
                tool_name,
                f"Network access denied by SANDBOX_NETWORK=deny. {BLOCKED_MESSAGE}",
            )
            return True
        command_text = tool_command_text(tool_name, args)
        roots_raw = _raw_extra_roots(args)
        digest = args_approval_digest(tool_name, command_text, extra_writable_roots=roots_raw)
        if is_yolo_mode(ctx.mw.config, ctx.session_id):
            record_sandbox_approval(ctx.session_id, "network", digest)
            return False
        description = (
            "Network access approval: this call requests network access. "
            f"Command: {command_text[:500]}"
        )
        approved, deny_reason = _sandbox_grant_interrupt(ctx, tool_call, tool_name, description)
        if approved:
            record_sandbox_approval(ctx.session_id, "network", digest)
            return False
        ctx.outcome.deny(tool_call, tool_name, deny_reason)
        return True


class ExtraWritableRootsApprovalHandler(ToolApprovalHandler):
    """Per-call ``extra_writable_roots`` request: validate + show an approval card."""

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        if tool_call.get("name", "") not in ("terminal", "python_repl"):
            return False
        return bool(_raw_extra_roots(tool_call.get("args", {})))

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        tool_name: str = tool_call.get("name", "")
        args: dict[str, Any] = tool_call.get("args", {})
        if read_policy() is SandboxPolicy.OFF:
            return False  # the tool layer rejects with the SANDBOX_POLICY=off message
        roots_raw = _raw_extra_roots(args)
        try:
            validated = validate_extra_writable_roots(roots_raw)
        except ValueError as exc:
            ctx.outcome.deny(
                tool_call,
                tool_name,
                f"Invalid extra_writable_roots: {exc}. {BLOCKED_MESSAGE}",
            )
            return True
        command_text = tool_command_text(tool_name, args)
        digest = args_approval_digest(tool_name, command_text, extra_writable_roots=roots_raw)
        if is_yolo_mode(ctx.mw.config, ctx.session_id):
            record_sandbox_approval(ctx.session_id, "extra_roots", digest)
            return False
        roots_lines = "\n".join(f"- {path}" for path in validated)
        description = (
            "Extra writable roots approval: this call requests temporary write access "
            f"to:\n{roots_lines}\nCommand: {command_text[:400]}"
        )
        approved, deny_reason = _sandbox_grant_interrupt(ctx, tool_call, tool_name, description)
        if approved:
            record_sandbox_approval(ctx.session_id, "extra_roots", digest)
            return False
        ctx.outcome.deny(tool_call, tool_name, deny_reason)
        return True


@dataclass
class TerminalApprovalHandler(ToolApprovalHandler):
    """Terminal tool: command approval pipeline (hardline/dangerous +
    sandbox-bypass + smart approval + dangerous-command interrupt)."""

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        return tool_call.get("name", "") == "terminal"

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        mw = ctx.mw
        tool_name: str = tool_call.get("name", "")
        tool_args: dict[str, Any] = tool_call.get("args", {})

        command = tool_args.get("commands", "") or tool_args.get("command", "")
        if isinstance(command, list):
            command = " && ".join(command)
        result: ApprovalResult = mw.approval.check_command(command, ctx.session_id)

        if result.blocked and result.decision == ApprovalDecision.DENY:
            ctx.outcome.deny(tool_call, tool_name, result.reason)
            return True

        # Sandbox-bypass approval gates explicit sandbox=False executions AND
        # the sandbox-degradation path: sandbox=True on an AUTO policy with no
        # usable backend runs unsandboxed, so the operator must approve it
        # before the tool's silent fallback happens. OFF and REQUIRED are NOT
        # routed here (OFF is the operator's choice, REQUIRED refuses in the
        # tool layer). Confirm-all already asks for every command via Layer 4,
        # so the degraded call falls through and that card carries the note.
        requested_sandbox = bool(tool_args.get("sandbox", True))
        from agent.tools.pub_base.sandbox import sandbox_degraded

        sandbox_degraded_to_unsandboxed = sandbox_degraded(requested_sandbox)
        confirm_all = is_confirm_all_mode(mw.config, ctx.session_id)

        # The tool layer's scope/policy denial is NOT repeated here —
        # _deny_sandbox_bypass in terminal.py owns it and raises ToolException
        # at execution.
        if not is_yolo_mode(mw.config, ctx.session_id) and (
            not requested_sandbox or (sandbox_degraded_to_unsandboxed and not confirm_all)
        ):
            if mw._turn_operator(ctx.state) is None:
                ctx.outcome.deny(tool_call, tool_name, _auto_deny_content())
                return True
            approved, deny_msg = mw._sandbox_bypass_interrupt(
                tool_call, tool_name, f"Command: {command}", ctx.session_id
            )
            if not approved:
                if deny_msg is not None:
                    ctx.outcome.artificial_tool_messages.append(deny_msg)
                return True
            # Approved bypass → the human explicitly approved THIS call
            # (full args shown); skip smart approval and the
            # dangerous-command re-prompt.
            ctx.outcome.approve(tool_call)
            return True

        # clawhub remote-npm execution always requires explicit human
        # confirmation — SMART auto-approval and the benign-command fast path
        # must not bypass the gate.
        clawhub_tag = detect_clawhub_command(command)

        # Smart approval (layer 6) — never in confirm-all mode: an LLM verdict
        # must not answer a gate the user asked to answer personally.
        if (
            not result.approved
            and mw.config.mode == ApprovalMode.SMART
            and not clawhub_tag
            and not confirm_all
            and not result.requires_user
        ):
            smart = mw.approval.smart_approve(command)
            if smart == SmartApprovalResult.APPROVE:
                ctx.outcome.approve(tool_call)
                return True
            if smart == SmartApprovalResult.DENY:
                ctx.outcome.deny(tool_call, tool_name, f"Smart approval denied. {BLOCKED_MESSAGE}")
                return True

        # If still not approved — or the call is clawhub remote execution —
        # use interrupt for human decision.
        if (clawhub_tag or not result.approved) and not is_yolo_mode(mw.config, ctx.session_id):
            if mw._turn_operator(ctx.state) is None:
                ctx.outcome.deny(tool_call, tool_name, _auto_deny_content())
                return True
            if clawhub_tag:
                description = f"clawhub remote npm execution ({clawhub_tag}): {command}"
            elif confirm_all:
                description = f"Confirm-all mode: approval needed before running: {command}"
                if sandbox_degraded_to_unsandboxed:
                    description += " (sandbox unavailable — runs unsandboxed)"
            else:
                description = f"Dangerous command: {command}"
            is_dangerous = bool(detect_dangerous_command(command)) or result.requires_user
            is_confirm_all = confirm_all
            # Only an ordinary command that reached the card may write a session
            # cache. Dangerous commands, confirm-all and clawhub remote execution
            # always ask again.
            can_cache = not is_dangerous and not is_confirm_all and not clawhub_tag
            # ``session`` is this project's extension of langchain's
            # DecisionType (approve / edit / reject / respond), so the list is
            # typed Any rather than a lie about the Literal.
            allowed_decisions: list[Any] = (
                ["approve", "session", "reject"] if can_cache else ["approve", "reject"]
            )
            action_request = ActionRequest(
                name=tool_name,
                args=tool_args,
                description=description,
            )
            review_config = ReviewConfig(
                action_name=tool_name,
                allowed_decisions=allowed_decisions,
            )
            try:
                freeze_heartbeat(ctx.session_id)
                hitl_response = interrupt(
                    HITLRequest(
                        action_requests=[action_request],
                        review_configs=[review_config],
                    )
                )
                unfreeze_heartbeat(ctx.session_id)
                decisions = hitl_response.get("decisions", [])
                decision_type = decisions[0]["type"] if decisions else ""
                if decision_type == "yolo":
                    set_session_yolo(ctx.session_id)
                    ctx.outcome.approve(tool_call)
                elif decision_type == "session" and can_cache:
                    mw.approval._apply_decision(
                        result.pattern_key or "escalated",
                        ApprovalDecision.SESSION,
                        ctx.session_id,
                        command,
                    )
                    ctx.outcome.approve(tool_call)
                elif decision_type == "approve":
                    ctx.outcome.approve(tool_call)
                else:
                    msg = (
                        (decisions[0].get("message") or "Rejected by user")
                        if decisions
                        else "No decision"
                    )
                    ctx.outcome.deny(tool_call, tool_name, f"User denied: {msg}. {BLOCKED_MESSAGE}")
            except GraphInterrupt:
                # Real HITL interrupt: let LangGraph persist it so the
                # frontend approval dialog can fire. Do NOT swallow it.
                raise
            except Exception as exc:
                logger.error(
                    "HITL approval interrupt failed; tool={} blocked without decision: {}",
                    tool_name,
                    exc,
                )
                ctx.outcome.deny(
                    tool_call, tool_name, f"Approval interrupt failed. {BLOCKED_MESSAGE}"
                )
            return True

        ctx.outcome.approve(tool_call)
        return True


class SandboxBypassApprovalHandler(ToolApprovalHandler):
    """python_repl: sandbox-bypass approval for ``sandbox=False`` calls.

    Same gate as terminal: human approval unless YOLO is active. Approved
    bypasses FALL THROUGH to the remaining handlers (plugin allow-through)
    — preserving the contract that python_repl is otherwise NOT
    intercepted. The tool layer's scope/policy denial is owned by
    _deny_sandbox_bypass in python_repl.py.
    """

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        mw = ctx.mw
        if tool_call.get("name", "") != "python_repl" or is_yolo_mode(mw.config, ctx.session_id):
            return False
        requested = bool(tool_call.get("args", {}).get("sandbox", True))
        if not requested:
            return True
        from agent.tools.pub_base.sandbox import sandbox_degraded

        return sandbox_degraded(requested)

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        tool_name: str = tool_call.get("name", "")
        if ctx.mw._turn_operator(ctx.state) is None:
            ctx.outcome.deny(tool_call, tool_name, _auto_deny_content())
            return True
        approved, deny_msg = ctx.mw._sandbox_bypass_interrupt(
            tool_call,
            tool_name,
            f"Query: {tool_call.get('args', {}).get('query', '')}",
            ctx.session_id,
        )
        if not approved:
            if deny_msg is not None:
                ctx.outcome.artificial_tool_messages.append(deny_msg)
            return True
        # Approved → fall through (no append): the plugin allow-through
        # layer keeps pass-through semantics.
        return False


class MemoryWriteApprovalHandler(ToolApprovalHandler):
    """Memory tool: write approval gate for add/replace actions."""

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        return tool_call.get("name", "") == "memory" and ctx.mw.config.write_approval_memory

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        tool_name: str = tool_call.get("name", "")
        tool_args: dict[str, Any] = tool_call.get("args", {})
        action = tool_args.get("action", "")
        if action not in ("add", "replace"):
            return False

        write_result = ctx.mw.write_gate.request_write(
            WriteTarget.MEMORY,
            json.dumps(tool_args),
            ctx.session_id,
        )
        if write_result.blocked:
            ctx.outcome.deny(tool_call, tool_name, write_result.reason)
            return True
        return False


class FirstCallConfirmationHandler(ToolApprovalHandler):
    """File-change gate for the two access modes that concern it.

    * ``confirm_all`` ("confirm before change") — EVERY change asks, ignoring any
      remembered confirmation and the ask-once flag below.
    * ``auto_edit`` ("automatic edit", the default) — the agent edits, and NOTHING
      here asks. That is the mode's meaning (the user's call): a file edit is
      licensed by the read-before-write license, the external-path card and
      `PathGuard`, not by a per-session prompt.
      ``first_call_confirmation_enabled`` restores an optional ask-once
      reminder (first use of a listed tool per session, then free).

    Covers the mutation surfaces no other handler intercepts (``write_file`` /
    ``patch_file`` — see ``first_call_confirmation_tools``); ``terminal`` /
    ``python_repl`` keep their own command and sandbox-bypass gates, and
    memory/skill writes keep the write gate.

    Scope rules, mirroring the rest of the HITL layer:

    * interactive turns only — a turn with no operator in scope (cron,
      heartbeat, subagent completion carrier) is left to its existing policy,
      because there is nobody to answer the prompt;
    * YOLO mode bypasses the gate like every other approval;
    * with the ask-once reminder ON, the decision is remembered per session
      (``HITL_CONFIRMED_TOOLS``) — one prompt per tool, not per call; a
      rejection is NOT remembered (the next call asks again);
    * confirm-all mode ignores that memory: every change asks, and nothing is
      remembered in that mode either, so leaving it restores the normal
      behaviour for whatever comes next.
    """

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        mw = ctx.mw
        tool_name: str = tool_call.get("name", "")
        if tool_name not in mw.config.first_call_confirmation_tools:
            return False
        if is_yolo_mode(mw.config, ctx.session_id):
            return False
        if mw._turn_operator(ctx.state) is None:
            return False
        if is_confirm_all_mode(mw.config, ctx.session_id):
            return True
        if not mw.config.first_call_confirmation_enabled:
            return False  # auto_edit: a file change never asks
        return tool_name not in _confirmed_tools(mw, ctx.session_id)

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        mw = ctx.mw
        tool_name: str = tool_call.get("name", "")
        tool_args: dict[str, Any] = tool_call.get("args", {})
        strict = is_confirm_all_mode(mw.config, ctx.session_id)
        action_request = ActionRequest(
            name=tool_name,
            args=tool_args,
            description=(
                f"Confirm-all mode: '{tool_name}' changes files on disk and every "
                "change needs approval."
                if strict
                else (
                    f"First use of '{tool_name}' in this session: it changes files on "
                    "disk. Approving allows this and later calls to it."
                )
            ),
        )
        review_config = ReviewConfig(
            action_name=tool_name,
            allowed_decisions=["approve", "reject"],
        )
        try:
            freeze_heartbeat(ctx.session_id)
            hitl_response = interrupt(
                HITLRequest(
                    action_requests=[action_request],
                    review_configs=[review_config],
                )
            )
            unfreeze_heartbeat(ctx.session_id)
            decisions = hitl_response.get("decisions", [])
            decision_type = decisions[0]["type"] if decisions else ""
            if decision_type == "yolo":
                set_session_yolo(ctx.session_id)
                ctx.outcome.approve(tool_call)
                return True
            if decision_type == "approve":
                if not strict:
                    _mark_confirmed(mw, ctx.session_id, tool_name)
                ctx.outcome.approve(tool_call)
                return True
            message = (
                (decisions[0].get("message") or "Rejected by user") if decisions else "No decision"
            )
            ctx.outcome.deny(tool_call, tool_name, _deny_content(f"User denied: {message}"))
            return True
        except GraphInterrupt:
            # Real HITL interrupt: let LangGraph persist it so the frontend
            # approval dialog can fire. Do NOT swallow it.
            raise
        except Exception as exc:
            logger.error(
                "HITL approval interrupt failed; tool={} blocked without decision: {}",
                tool_name,
                exc,
            )
            ctx.outcome.deny(tool_call, tool_name, f"Approval interrupt failed. {BLOCKED_MESSAGE}")
            return True


def _confirmed_tools(mw: HumanInTheLoop, session_id: str) -> set[str]:
    """Tools already confirmed by a human in this session."""
    stored = mw._get_state(session_id, HITL_CONFIRMED_TOOLS_KEY, []) or []
    return {str(name) for name in stored} if isinstance(stored, (list, set, tuple)) else set()


def _mark_confirmed(mw: HumanInTheLoop, session_id: str, tool_name: str) -> None:
    """Remember that *tool_name* was confirmed for this session."""
    confirmed = _confirmed_tools(mw, session_id)
    confirmed.add(tool_name)
    mw._set_state(session_id, HITL_CONFIRMED_TOOLS_KEY, sorted(confirmed))


class InterruptOnApprovalHandler(ToolApprovalHandler):
    """Configured ``interrupt_on`` tools: interrupt with per-tool allowed
    decisions (approve / edit / reject)."""

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        return tool_call.get("name", "") in ctx.mw._interrupt_on

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        mw = ctx.mw
        tool_name: str = tool_call.get("name", "")
        tool_args: dict[str, Any] = tool_call.get("args", {})
        operator = mw._turn_operator(ctx.state)
        evaluation = mw.approval.store.evaluate(
            tool_name, tool_args, ctx.session_id, operator=operator
        )
        if evaluation.verdict is ApprovalVerdict.DENY:
            fallback = f"Tool '{tool_name}' is denied for this session"
            ctx.outcome.deny(tool_call, tool_name, _deny_content(evaluation.reason or fallback))
            return True
        if evaluation.verdict is ApprovalVerdict.ALLOW:
            ctx.outcome.approve(tool_call)
            return True
        config: InterruptOnConfig = mw._interrupt_on[tool_name]
        description_value = config.get("description")
        if callable(description_value):
            description = description_value(tool_call, ctx.state, ctx.runtime)
        elif description_value is not None:
            description = description_value
        else:
            description = f"{mw.config.description_prefix}\n\nTool: {tool_name}\nArgs: {tool_args}"

        action_request = ActionRequest(
            name=tool_name,
            args=tool_args,
            description=description,
        )
        review_config = ReviewConfig(
            action_name=tool_name,
            allowed_decisions=config["allowed_decisions"],
        )
        from .approval_scope import NO_OPERATOR_MESSAGE, no_operator_in_scope

        if no_operator_in_scope():
            # Nobody is present to answer, so suspending would strand the turn.
            logger.info("HITL: headless turn — auto-denying {}", tool_name)
            ctx.outcome.deny(tool_call, tool_name, NO_OPERATOR_MESSAGE)
            return True
        try:
            freeze_heartbeat(ctx.session_id)
            hitl_response = interrupt(
                HITLRequest(
                    action_requests=[action_request],
                    review_configs=[review_config],
                )
            )
            unfreeze_heartbeat(ctx.session_id)
            decisions = hitl_response.get("decisions", [])
            if not decisions:
                ctx.outcome.deny(tool_call, tool_name, f"No decision received. {BLOCKED_MESSAGE}")
                return True

            decision = decisions[0]
            allowed = config["allowed_decisions"]
            if decision["type"] == "yolo":
                set_session_yolo(ctx.session_id)
                ctx.outcome.approve(tool_call)
            elif decision["type"] == "approve" and "approve" in allowed:
                ctx.outcome.approve(tool_call)
                mw.approval.approve_tool_for_session(
                    tool_name, tool_args, ctx.session_id, operator=operator
                )
            elif decision["type"] == "edit" and "edit" in allowed:
                edited = decision.get("edited_action", {})
                revised_tc: Any = dict(tool_call)
                revised_tc["args"] = edited.get("args", tool_args)
                revised_tc["name"] = edited.get("name", tool_name)
                ctx.outcome.approve(revised_tc)
            elif decision["type"] == "reject" and "reject" in allowed:
                msg = decision.get("message", f"User rejected {tool_name}")
                ctx.outcome.deny(tool_call, tool_name, f"{msg}. {BLOCKED_MESSAGE}")
                mw.approval.deny_tool_for_session(
                    tool_name,
                    tool_args,
                    ctx.session_id,
                    operator=operator,
                    reason=f"User denied: {msg}",
                )
            else:
                ctx.outcome.deny(
                    tool_call, tool_name, f"Unexpected decision type. {BLOCKED_MESSAGE}"
                )
        except GraphInterrupt:
            # Real HITL interrupt: let LangGraph persist it so the
            # frontend approval dialog can fire. Do NOT swallow it.
            raise
        except Exception as exc:
            logger.error(
                "HITL approval interrupt failed; tool={} blocked without decision: {}",
                tool_name,
                exc,
            )
            ctx.outcome.deny(tool_call, tool_name, f"Approval interrupt failed. {BLOCKED_MESSAGE}")
        return True


class HighRiskKeywordApprovalHandler(ToolApprovalHandler):
    """High-risk keyword gate (main agent only — children have no HITL).

    Scans the tool-call arguments of the tools whose text can carry a dangerous
    operation (terminal / python_repl / PTC / MCP). A ``block`` keyword hit
    interrupts for a human decision unless the session already recorded an
    approval for that keyword+tool(+args). Once the operation has EXECUTED, a
    repeat is refused outright with the first result (no card) — the
    verify-retest guard. YOLO skips the card for reversible tools only; a
    high-risk non-idempotent tool (PTC / MCP) still asks, because its effect is
    irreversible. Children never reach this handler; ToolGuardrails answers
    them with ``[NEEDS_APPROVAL]`` instead.
    """

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        from agent.tools.pub_base.high_risk_gate import guard_enabled
        from agent.tools.pub_base.high_risk_policy import should_scan_keywords_by_name

        if not guard_enabled():
            # The whole guard is switched off: no card, no ledger refusal.
            return False
        return should_scan_keywords_by_name(str(tool_call.get("name", "")))

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        from agent.tools.pub_base.high_risk_guard_store import (
            args_hash as guard_args_hash,
            default_store,
            scan_high_risk_keywords,
        )
        from agent.tools.pub_base.high_risk_policy import should_scan_keywords_by_name

        mw = ctx.mw
        tool_name: str = str(tool_call.get("name", ""))
        tool_args: dict[str, Any] = tool_call.get("args", {}) or {}
        if not should_scan_keywords_by_name(tool_name):
            return False
        store = default_store()
        blockers = store.load_active_blockers(ctx.session_id)
        hit = scan_high_risk_keywords(
            json.dumps(tool_args, ensure_ascii=False, default=str), blockers
        )
        if hit is None:
            return False

        # A recorded approval for this exact call short-circuits the card.
        digest = guard_args_hash(tool_name, tool_args)
        for entry in self._approvals(mw, ctx.session_id):
            if str(entry.get("keyword") or "").lower() != hit.keyword.lower():
                continue
            if str(entry.get("tool") or "") not in {"", tool_name}:
                continue
            if str(entry.get("args_hash") or "") not in {"", digest}:
                continue
            ctx.outcome.approve(tool_call)
            return True

        entry = store.get_keyword(ctx.session_id, hit.keyword)
        if entry is not None and entry.get("executed"):
            summary = str(entry.get("result_summary") or "")[:200]
            ctx.outcome.deny(
                tool_call,
                tool_name,
                f"High-risk keyword '{hit.keyword}' already ran in this session. "
                f"First result: {summary}. A repeat is refused.",
            )
            return True

        irreversible = tool_name.startswith("mcp__") or tool_name == "execute_code"
        if is_yolo_mode(mw.config, ctx.session_id) and not irreversible:
            # full_access trusts reversible tools; the operation ledger (if any)
            # is enforced by ToolGuardrails, not by a prompt.
            return False
        if mw._turn_operator(ctx.state) is None:
            ctx.outcome.deny(tool_call, tool_name, _auto_deny_content())
            return True

        description = (
            f"High-risk keyword '{hit.keyword}' in this {tool_name} call. "
            f"Approve to run it once; the operation is then marked executed and a "
            f"repeat is refused until the marker is cleared. Context: {hit.context[:160]}"
        )
        action_request = ActionRequest(name=tool_name, args=tool_args, description=description)
        review_config = ReviewConfig(action_name=tool_name, allowed_decisions=["approve", "reject"])
        try:
            freeze_heartbeat(ctx.session_id)
            hitl_response = interrupt(
                HITLRequest(
                    action_requests=[action_request],
                    review_configs=[review_config],
                )
            )
            unfreeze_heartbeat(ctx.session_id)
            decisions = hitl_response.get("decisions", [])
            decision_type = decisions[0]["type"] if decisions else ""
            if decision_type == "approve":
                self._record_approval(mw, ctx.session_id, hit.keyword, tool_name, digest)
                ctx.outcome.approve(tool_call)
                return True
            message = (
                (decisions[0].get("message") or "Rejected by user") if decisions else "No decision"
            )
            ctx.outcome.deny(
                tool_call,
                tool_name,
                _deny_content(f"User denied the high-risk keyword '{hit.keyword}': {message}"),
            )
            return True
        except GraphInterrupt:
            raise
        except Exception as exc:
            logger.error(
                "HITL approval interrupt failed; tool={} blocked without decision: {}",
                tool_name,
                exc,
            )
            ctx.outcome.deny(tool_call, tool_name, f"Approval interrupt failed. {BLOCKED_MESSAGE}")
            return True

    @staticmethod
    def _approvals(mw: HumanInTheLoop, session_id: str) -> list[dict[str, Any]]:
        stored = mw._get_state(session_id, StateKey.KEYWORD_APPROVALS, []) or []
        if not isinstance(stored, list):
            return []
        return [entry for entry in stored if isinstance(entry, dict)]

    @classmethod
    def _record_approval(
        cls,
        mw: HumanInTheLoop,
        session_id: str,
        keyword: str,
        tool_name: str,
        args_digest: str,
    ) -> None:
        approvals = cls._approvals(mw, session_id)
        entry = {"keyword": keyword, "tool": tool_name, "args_hash": args_digest}
        if entry not in approvals:
            approvals.append(entry)
        # Bound the list: the oldest approvals fall off first.
        mw._set_state(session_id, StateKey.KEYWORD_APPROVALS, approvals[-50:])


class PluginToolApprovalHandler(ToolApprovalHandler):
    """Plugin-escalated tool approval (layer 10) — catch-all for every
    tool call not consumed by an earlier handler."""

    def matches(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        return True

    def handle(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        tool_name: str = tool_call.get("name", "")
        tool_args: dict[str, Any] = tool_call.get("args", {})
        tool_approval = ctx.mw.approval.request_tool_approval(tool_name, tool_args, ctx.session_id)
        if tool_approval.blocked:
            ctx.outcome.deny(tool_call, tool_name, tool_approval.reason)
            return True
        ctx.outcome.approve(tool_call)
        return True


class ApprovalHandlerRegistry:
    """Ordered chain of tool-approval strategies.

    ``dispatch`` walks the handlers in registration order: the first
    handler that consumes the tool call ends the walk; a ``False`` return
    falls through to the next matching handler.
    """

    def __init__(self, handlers: Sequence[ToolApprovalHandler] | None = None):
        if handlers is None:
            handlers = (
                NetworkAccessApprovalHandler(),
                ExtraWritableRootsApprovalHandler(),
                TerminalApprovalHandler(),
                SandboxBypassApprovalHandler(),
                MemoryWriteApprovalHandler(),
                FirstCallConfirmationHandler(),
                InterruptOnApprovalHandler(),
                HighRiskKeywordApprovalHandler(),
                PluginToolApprovalHandler(),
            )
        self._handlers: list[ToolApprovalHandler] = list(handlers)

    def register(self, handler: ToolApprovalHandler) -> None:
        self._handlers.append(handler)

    def dispatch(self, tool_call: ToolCall, ctx: ApprovalContext) -> bool:
        """Route one tool call through the chain.

        Returns ``True`` when a handler consumed the call.
        """
        for handler in self._handlers:
            if handler.matches(tool_call, ctx) and handler.handle(tool_call, ctx):
                return True
        return False
