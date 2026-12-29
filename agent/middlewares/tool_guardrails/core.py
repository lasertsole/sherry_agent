from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, cast
from collections.abc import Awaitable, Callable, Mapping

from loguru import logger
from langgraph.runtime import Runtime
from langgraph.typing import ContextT
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from typing import override
from langchain_core.messages import AIMessage, ToolMessage
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import ModelRequest, ModelResponse

from runtime import StateKey, state_register_mem
from runtime.session.scope import SessionScope
from config.features import TOOL_GUARDRAILS
from agent.middlewares.base import args_hash, require_session_id
from agent.tools.pub_base.high_risk_gate import (
    check_high_risk_call,
    record_high_risk_intent,
    record_high_risk_result,
    resolve_approval_scope,
)


def _record_guardrail_event(
    session_id: str, action: GuardrailAction, tool_name: str, reason: str
) -> None:
    """Fail-open trace of one guardrail decision (trajectory + counter key)."""
    if action == GuardrailAction.ALLOW:
        return
    try:
        from agent.trajectory_events import record_trajectory_event

        record_trajectory_event(
            session_id,
            "guardrail",
            {"action": action.value, "tool_name": tool_name, "reason": reason},
        )
        key = f"_guardrail_{action.value}_{tool_name}"
        current = int(state_register_mem.get_state(session_id, key, 0) or 0)
        state_register_mem.set_state(session_id, key, current + 1)
    except Exception:  # noqa: BLE001 - observability must not change the decision
        logger.debug("guardrail event trace failed (fail-open)", exc_info=True)


class GuardrailAction(StrEnum):
    ALLOW = "allow"
    WARN = "warn"
    BLOCK = "block"
    HALT = "halt"


@dataclass
class ToolCallGuardrailConfig:
    # Bound to the feature registry (single source of truth); names preserved.
    warnings_enabled: bool = TOOL_GUARDRAILS["warnings_enabled"]
    hard_stop_enabled: bool = TOOL_GUARDRAILS["hard_stop_enabled"]
    exact_failure_warn_after: int = TOOL_GUARDRAILS["exact_failure_warn_after"]
    exact_failure_block_after: int = TOOL_GUARDRAILS["exact_failure_block_after"]
    same_tool_failure_warn_after: int = TOOL_GUARDRAILS["same_tool_failure_warn_after"]
    same_tool_failure_halt_after: int = TOOL_GUARDRAILS["same_tool_failure_halt_after"]
    no_progress_warn_after: int = TOOL_GUARDRAILS["no_progress_warn_after"]
    no_progress_block_after: int = TOOL_GUARDRAILS["no_progress_block_after"]
    ping_pong_warn_after: int = TOOL_GUARDRAILS["ping_pong_warn_after"]
    ping_pong_block_after: int = TOOL_GUARDRAILS["ping_pong_block_after"]
    arg_churn_min_calls_per_variant: int = TOOL_GUARDRAILS["arg_churn_min_calls_per_variant"]
    arg_churn_warn_after: int = TOOL_GUARDRAILS["arg_churn_warn_after"]
    arg_churn_block_after: int = TOOL_GUARDRAILS["arg_churn_block_after"]
    result_repetition_warn_after: int = TOOL_GUARDRAILS["result_repetition_warn_after"]
    result_repetition_block_after: int = TOOL_GUARDRAILS["result_repetition_block_after"]
    streak_warn_after: int = TOOL_GUARDRAILS["streak_warn_after"]
    streak_max_warnings_per_turn: int = TOOL_GUARDRAILS["streak_max_warnings_per_turn"]
    recovery_mode_enabled: bool = TOOL_GUARDRAILS["recovery_mode_enabled"]
    recovery_max_violations: int = TOOL_GUARDRAILS["recovery_max_violations"]
    blocked_tool_halt_after: int = TOOL_GUARDRAILS["blocked_tool_halt_after"]


@dataclass
class _ToolCallRecord:
    name: str
    args_hash: str
    is_error: bool
    result_hash: str | None = None
    #: Output hash for every successful result (also non-idempotent tools) so
    #: ping-pong stagnation can see repeating non-idempotent outputs.
    output_hash: str | None = None
    # True when this call returned a result some earlier call of the same tool
    # already produced (no progress); a changed result is progress.
    is_stagnant: bool = False


@dataclass
class _TurnGuardrailState:
    records: list[_ToolCallRecord] = field(default_factory=list)
    exact_failure_counts: dict[str, int] = field(default_factory=dict)
    same_tool_failure_counts: dict[str, int] = field(default_factory=dict)
    no_progress_counts: dict[str, int] = field(default_factory=dict)
    blocked_tools: set[str] = field(default_factory=set)
    #: How many times the model re-called an already-blocked tool this turn;
    #: crossing ``blocked_tool_halt_after`` ends the turn instead of answering
    #: BLOCK forever.
    blocked_tool_repeats: dict[str, int] = field(default_factory=dict)
    halt_decision: GuardrailAction | None = None
    ping_pong_counts: dict[str, int] = field(default_factory=dict)
    arg_churn_variants: dict[tuple[str, str], int] = field(default_factory=dict)
    #: Signature-level repetition (tool + stable args). The status-blind signal
    #: catches successful-but-useless repeats the failure paths cannot see.
    last_signature: str | None = None
    signature_streak: int = 0
    streak_warning_count: int = 0
    #: Exact tool+args signatures blocked after the warning budget was spent.
    blocked_signatures: set[str] = field(default_factory=set)
    #: Per-tool consecutive identical results for NON-idempotent tools. The
    #: signature streak cannot see this loop: its arguments differ (probe1.py,
    #: probe2.py, …) while the output stays byte-identical.
    last_result_hash_by_tool: dict[str, str] = field(default_factory=dict)
    result_repetition_streaks: dict[str, int] = field(default_factory=dict)
    result_repetition_warned: set[str] = field(default_factory=set)
    #: Total tool calls in the current turn (reset in before_agent).
    turn_tool_calls: int = 0
    #: Last turn_tool_calls count when each same-tool+same-args signature fired.
    signature_last_call: dict[str, int] = field(default_factory=dict)
    #: Last turn_tool_calls count when each same-tool+same-result target fired.
    #: Key is ``"<tool>:<output_hash>"``.
    result_last_call: dict[str, int] = field(default_factory=dict)
    #: Existing intercept counts for blocked repetition targets. The signature
    #: target is keyed by its signature string; the result target by
    #: ``"<tool>:<output_hash>"``. Decayed globally once stale for >10 calls.
    signature_intercepts: dict[str, int] = field(default_factory=dict)
    result_intercepts: dict[str, int] = field(default_factory=dict)
    #: Recent successful source-edit signatures that actually cleared stale
    #: guardrail blocks. Kept across clears so repeating the same edit (or an
    #: A<->B edit cycle) cannot wipe the repetition history on every call.
    edit_signatures: list[str] = field(default_factory=list)
    last_pathology: tuple[str, int, int] | None = None
    recovery_mode: bool = False
    recovery_violation_count: int = 0


_GUARDRAIL_STATE_KEY = StateKey.TOOL_GUARDRAIL_STATE

#: A stale repetition/result target (more than this many other tool calls
#: since its last occurrence) loses one intercept count per tool call.
STALE_INTERCEPT_DECAY_GAP = 10

#: English tool-error returned when a repeated/no-progress call is intercepted.
NO_PROGRESS_BLOCK_MESSAGE = "This tool is blocked due to no progress. Please retry later."

#: Per-session mutation locks for the guardrail state (see _state_lock).
_STATE_LOCKS: SessionScope[threading.Lock] = SessionScope("tool_guardrails.state_locks")
#: Reentrant guard shared with the holder — one lock, not two ad-hoc globals.
_STATE_LOCKS_GUARD = _STATE_LOCKS.lock
_MAX_RECORDS = 200


def clear_session_state(session_id: str) -> bool:
    """Drop one session's mutation lock (session purge).

    The lock map is keyed by session id and had no other pruning path, so a
    long-lived server retained one entry per session it ever guarded.
    """
    with _STATE_LOCKS_GUARD:
        return _STATE_LOCKS.pop(session_id, None) is not None


_ACTION_RANK = {
    GuardrailAction.ALLOW: 0,
    GuardrailAction.WARN: 1,
    GuardrailAction.BLOCK: 2,
    GuardrailAction.HALT: 3,
}


def chain_action(
    config: ToolCallGuardrailConfig, count: int, warn_after: int, block_after: int
) -> GuardrailAction | None:
    """Standard escalation chain; None when no threshold is crossed."""
    if config.hard_stop_enabled and count >= block_after:
        return GuardrailAction.HALT
    if count >= block_after:
        return GuardrailAction.BLOCK
    if config.warnings_enabled and count >= warn_after:
        return GuardrailAction.WARN
    return None


def streak_threshold(config: ToolCallGuardrailConfig, tool: Any, tool_name: str) -> int:
    """Signature-streak threshold, tool metadata first, config default second."""
    metadata = getattr(tool, "metadata", None)
    if isinstance(metadata, dict):
        value = metadata.get("streak_warn_after")
        if isinstance(value, int) and value > 0:
            return value
    return config.streak_warn_after


def signature(tool_name: str, args_hash: str) -> str:
    """Stable tool+args identity used by the signature streak."""
    return f"{tool_name}:{args_hash}"


def update_signature_streak(gs: _TurnGuardrailState, tool_name: str, args_hash: str) -> None:
    """Advance the status-blind tool+args streak."""
    current = signature(tool_name, args_hash)
    if gs.last_signature == current:
        gs.signature_streak += 1
    else:
        gs.last_signature = current
        gs.signature_streak = 1


def is_test_file_read(tool_name: str, tool_args: dict[str, Any] | None) -> bool:
    """A read_file on a test path is acceptance feedback, not probing."""
    if tool_name != "read_file" or not isinstance(tool_args, dict):
        return False
    raw = str(tool_args.get("path") or tool_args.get("file_path") or "").strip()
    if not raw:
        return False
    parts = raw.replace("\\", "/").split("/")
    name = parts[-1] if parts else ""
    return "tests" in parts or name.startswith("test_") or name.endswith("_test.py")


@dataclass(frozen=True)
class PathologyContext:
    """One tool call's inputs, shared by every pathology detector."""

    gs: _TurnGuardrailState
    config: ToolCallGuardrailConfig
    tool_name: str
    args_hash: str
    result_hash: str | None
    is_error: bool
    is_idempotent: bool
    is_stagnant: bool
    tool: Any | None
    output_hash: str | None
    test_read: bool


class PathologyDetector(Protocol):
    """Strategy: inspect one call and return the action it justifies."""

    name: str

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        """Return ``action`` or an escalated one; never downgrade."""
        ...


class ExactFailureDetector:
    """Exact tool+args failures escalating on repetition."""

    name = "exact_failure"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        if not ctx.is_error:
            return action
        gs, config = ctx.gs, ctx.config
        key = f"{ctx.tool_name}:{ctx.args_hash}"
        gs.exact_failure_counts[key] = gs.exact_failure_counts.get(key, 0) + 1
        candidate = chain_action(
            config,
            gs.exact_failure_counts[key],
            config.exact_failure_warn_after,
            config.exact_failure_block_after,
        )
        return _higher(action, candidate)


class SameToolFailureDetector:
    """Same-tool failure accumulation, escalating independently of args."""

    name = "same_tool_failure"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        if not ctx.is_error:
            return action
        gs, config = ctx.gs, ctx.config
        gs.same_tool_failure_counts[ctx.tool_name] = (
            gs.same_tool_failure_counts.get(ctx.tool_name, 0) + 1
        )
        candidate = chain_action(
            config,
            gs.same_tool_failure_counts[ctx.tool_name],
            config.same_tool_failure_warn_after,
            config.same_tool_failure_halt_after,
        )
        return _higher(action, candidate)


class NoProgressDetector:
    """Idempotent success reproducing an earlier result is no progress."""

    name = "no_progress"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        if ctx.is_error or not ctx.is_idempotent or ctx.result_hash is None or ctx.test_read:
            return action
        gs, config = ctx.gs, ctx.config
        for record in reversed(gs.records):
            if record.name != ctx.tool_name or record.result_hash != ctx.result_hash:
                continue
            key = f"{ctx.tool_name}:{ctx.result_hash}"
            gs.no_progress_counts[key] = gs.no_progress_counts.get(key, 0) + 1
            candidate = chain_action(
                config,
                gs.no_progress_counts[key],
                config.no_progress_warn_after,
                config.no_progress_block_after,
            )
            return _higher(action, candidate)
        return action


class PingPongDetector:
    """Two consecutive no-progress calls in either direction.

    Stagnation is tracked by output hash for both idempotent and non-idempotent
    tools, so a terminal A->B->C cycle whose outputs repeat still counts.
    """

    name = "ping_pong"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        if ctx.test_read or action not in (GuardrailAction.ALLOW, GuardrailAction.WARN):
            return action
        gs, config = ctx.gs, ctx.config
        if len(gs.records) < 2:
            return action
        previous = gs.records[-2]
        pair_key = ",".join(sorted([previous.name, ctx.tool_name]))
        if not (ctx.is_stagnant and previous.is_stagnant):
            for key in gs.ping_pong_counts:
                gs.ping_pong_counts[key] = 0
            gs.ping_pong_counts[pair_key] = 0
            return action
        gs.ping_pong_counts[pair_key] = gs.ping_pong_counts.get(pair_key, 0) + 1
        count = gs.ping_pong_counts[pair_key]
        candidate = chain_action(
            config, count, config.ping_pong_warn_after, config.ping_pong_block_after
        )
        if candidate is not None:
            gs.last_pathology = ("ping_pong", count, config.ping_pong_block_after)
        return _higher(action, candidate)


class ArgumentChurnDetector:
    """The same tool churning through many stagnant argument variants."""

    name = "argument_churn"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        if ctx.test_read or action not in (GuardrailAction.ALLOW, GuardrailAction.WARN):
            return action
        gs, config = ctx.gs, ctx.config
        if ctx.is_error:
            return action
        if not ctx.is_stagnant:
            if ctx.result_hash is None:
                gs.arg_churn_variants.clear()
            return action
        key = (ctx.tool_name, ctx.args_hash)
        gs.arg_churn_variants[key] = gs.arg_churn_variants.get(key, 0) + 1
        distinct = sum(
            1
            for count in gs.arg_churn_variants.values()
            if count >= config.arg_churn_min_calls_per_variant
        )
        candidate = chain_action(
            config, distinct, config.arg_churn_warn_after, config.arg_churn_block_after
        )
        if candidate is not None:
            gs.last_pathology = ("argument_churn", distinct, config.arg_churn_block_after)
        return _higher(action, candidate)


class ResultRepetitionDetector:
    """Non-idempotent tool returning byte-identical results across calls."""

    name = "result_repetition"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        if action == GuardrailAction.HALT or ctx.is_error or ctx.is_idempotent:
            return action
        if ctx.output_hash is None:
            return action
        gs, config = ctx.gs, ctx.config
        previous = gs.last_result_hash_by_tool.get(ctx.tool_name)
        if previous == ctx.output_hash:
            streak = gs.result_repetition_streaks.get(ctx.tool_name, 0) + 1
        else:
            streak = 1
            gs.last_result_hash_by_tool[ctx.tool_name] = ctx.output_hash
        gs.result_repetition_streaks[ctx.tool_name] = streak

        if streak >= config.result_repetition_block_after:
            candidate = GuardrailAction.HALT if config.hard_stop_enabled else GuardrailAction.BLOCK
            if _ACTION_RANK[candidate] > _ACTION_RANK[action]:
                gs.last_pathology = (
                    "result_repetition",
                    streak,
                    config.result_repetition_block_after,
                )
                return candidate
            return action
        if (
            streak >= config.result_repetition_warn_after
            and ctx.tool_name not in gs.result_repetition_warned
        ):
            gs.result_repetition_warned.add(ctx.tool_name)
            if action == GuardrailAction.ALLOW and config.warnings_enabled:
                gs.last_pathology = (
                    "result_repetition",
                    streak,
                    config.result_repetition_block_after,
                )
                return GuardrailAction.WARN
        return action


class SignatureRepetitionDetector:
    """Status-blind repeated tool+args call with a bounded warning budget."""

    name = "tool_repetition"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        if action != GuardrailAction.ALLOW or not ctx.config.warnings_enabled or ctx.test_read:
            return action
        gs, config = ctx.gs, ctx.config
        threshold = streak_threshold(config, ctx.tool, ctx.tool_name)
        if gs.signature_streak < threshold:
            return action
        current = signature(ctx.tool_name, ctx.args_hash)
        gs.last_pathology = ("tool_repetition", gs.signature_streak, threshold)
        if gs.streak_warning_count < config.streak_max_warnings_per_turn:
            gs.streak_warning_count += 1
            result = GuardrailAction.WARN
        else:
            gs.blocked_signatures.add(current)
            result = GuardrailAction.HALT if config.hard_stop_enabled else GuardrailAction.BLOCK
        gs.signature_streak = 0
        return result


class RecoveryEscalationDetector:
    """First BLOCK enters recovery; further blocks become violations, then HALT."""

    name = "recovery_mode"

    def detect(self, ctx: PathologyContext, action: GuardrailAction) -> GuardrailAction:
        gs, config = ctx.gs, ctx.config
        if action != GuardrailAction.BLOCK or not config.recovery_mode_enabled:
            return action
        kind = gs.last_pathology[0] if gs.last_pathology is not None else None
        if kind in ("tool_repetition", "result_repetition"):
            return action
        if not gs.recovery_mode:
            gs.recovery_mode = True
            return action
        gs.recovery_violation_count += 1
        if gs.recovery_violation_count > config.recovery_max_violations:
            return GuardrailAction.HALT
        return action


def _higher(action: GuardrailAction, candidate: GuardrailAction | None) -> GuardrailAction:
    """Escalation-only merge: a detector can never weaken an earlier decision."""
    if candidate is None:
        return action
    return candidate if _ACTION_RANK[candidate] > _ACTION_RANK[action] else action


#: Ordered detector chain. Adding a pathology means adding one class here.
PATHOLOGY_DETECTORS: tuple[PathologyDetector, ...] = (
    ExactFailureDetector(),
    SameToolFailureDetector(),
    NoProgressDetector(),
    PingPongDetector(),
    ArgumentChurnDetector(),
    ResultRepetitionDetector(),
    SignatureRepetitionDetector(),
    RecoveryEscalationDetector(),
)


class HighRiskGuard:
    """High-risk keyword scan and executed-operation ledger orchestration.

    The decision table stays in ``agent.tools.pub_base.high_risk_gate`` (shared
    with the PTC RPC server and LDW leaf); this class owns only the ToolMessage
    refusal and the in-flight ledger marker around the handler.
    """

    def __init__(self, session_id_of: Callable[[dict[str, Any]], str]) -> None:
        self._session_id_of = session_id_of

    @staticmethod
    def call_parts(request: ToolCallRequest) -> tuple[Any, str, dict[str, Any]]:
        """(tool, tool_name, args) of one request, tolerating a missing tool."""
        tool = getattr(request, "tool", None)
        tool_call = getattr(request, "tool_call", None) or {}
        name = str(tool_call.get("name") or getattr(tool, "name", "") or "unknown")
        raw_args = tool_call.get("args")
        return tool, name, raw_args if isinstance(raw_args, dict) else {}

    def gate(self, request: ToolCallRequest) -> tuple[ToolMessage | None, str | None, str]:
        """Check the ledger, then scan keywords; return the refusal if any."""
        tool, name, args = self.call_parts(request)
        try:
            session_id = self._session_id_of(request.state)
        except Exception:  # noqa: BLE001 - no session id means no durable guard scope
            return None, None, ""
        decision = check_high_risk_call(
            session_id=session_id,
            scope=resolve_approval_scope(session_id),
            tool_name=name,
            tool=tool,
            args=args,
        )
        if decision.refusal is None:
            return None, decision.hit_keyword, decision.scope
        tool_call = getattr(request, "tool_call", None) or {}
        return (
            ToolMessage(
                content=decision.refusal,
                name=name,
                tool_call_id=str(tool_call.get("id") or ""),
                status="error",
            ),
            None,
            decision.scope,
        )

    def record_result(
        self,
        request: ToolCallRequest,
        result: ToolMessage,
        hit_keyword: str | None,
        scope: str,
    ) -> None:
        """Record the execution (committed or failed) in the ledger."""
        tool, name, args = self.call_parts(request)
        record_high_risk_result(
            scope=scope,
            tool_name=name,
            tool=tool,
            args=args,
            result_text=str(getattr(result, "content", "") or ""),
            status=str(getattr(result, "status", "") or ""),
            hit_keyword=hit_keyword,
        )

    def record_intent(self, request: ToolCallRequest, scope: str) -> None:
        """Write the in-flight marker before the handler runs."""
        tool, name, args = self.call_parts(request)
        record_high_risk_intent(scope=scope, tool_name=name, tool=tool, args=args)

    def record_failure(self, request: ToolCallRequest, scope: str, hit_keyword: str | None) -> None:
        """Mark a raising call failed so the next identical call may run."""
        tool, name, args = self.call_parts(request)
        record_high_risk_result(
            scope=scope,
            tool_name=name,
            tool=tool,
            args=args,
            result_text="",
            status="error",
            hit_keyword=hit_keyword,
        )


class ToolGuardrails(AgentMiddleware):
    """Detect and break tool-call loops.

    Parameters
    ----------
    config : ToolCallGuardrailConfig
        Tuning thresholds.  See :class:`ToolCallGuardrailConfig` defaults.
    """

    def __init__(
        self,
        config: ToolCallGuardrailConfig | None = None,
    ):
        super().__init__()
        self.config = config or ToolCallGuardrailConfig()
        self._high_risk = HighRiskGuard(self._get_session_id)

    def _is_idempotent(
        self, tool_name: str, tool: Any, tool_args: dict[str, Any] | None = None
    ) -> bool:
        """Resolve idempotency for THIS call.

        ``idempotent`` applies to the whole tool. A grouped tool whose actions
        differ may instead declare ``idempotent_actions``; that allowlist is
        checked against the call's ``action`` argument and takes precedence.
        """
        if tool is None or not isinstance(getattr(tool, "metadata", None), dict):
            return False
        metadata = tool.metadata
        action_allowlist = metadata.get("idempotent_actions")
        if isinstance(action_allowlist, set | frozenset | list | tuple):
            action = tool_args.get("action") if isinstance(tool_args, dict) else None
            return isinstance(action, str) and action in action_allowlist
        if metadata.get("idempotent") is not None:
            return bool(metadata["idempotent"])
        return False

    def _get_session_id(self, state: Mapping[str, Any]) -> str:
        return require_session_id(state, "ToolGuardrails: session_id is required")

    def _get_state(self, session_id: str) -> _TurnGuardrailState:
        return state_register_mem.get_state(session_id, _GUARDRAIL_STATE_KEY, _TurnGuardrailState())

    @staticmethod
    def _state_lock(session_id: str) -> threading.Lock:
        """The per-session lock serializing read-modify-write of the state.

        ToolNode executes a step's parallel tool calls concurrently, and
        ``_get_state`` hands back the SAME object: two calls appending to
        ``records`` / incrementing counters without this lock can drop or
        double-count an entry, which then trips a wrong BLOCK/HALT. The guarded
        section is pure Python (no awaits inside).
        """
        with _STATE_LOCKS_GUARD:
            lock = _STATE_LOCKS.get(session_id)
            if lock is None:
                lock = threading.Lock()
                _STATE_LOCKS[session_id] = lock
            return lock

    def _save_state(self, session_id: str, state: _TurnGuardrailState) -> None:
        state_register_mem.set_state(session_id, _GUARDRAIL_STATE_KEY, state)

    @staticmethod
    def _result_hash(content: str) -> str:
        return hashlib.md5(
            content.encode(errors="surrogateescape"), usedforsecurity=False
        ).hexdigest()

    @staticmethod
    def _clears_blocks_on_progress(tool: Any) -> bool:
        """True for a tool whose successful call invalidates stale loop blocks.

        A source edit (``patch_file``) is the canonical case: the model's
        probes were answered by the OLD file, so keeping the tool blocked would
        prevent it from verifying the new candidate. The flag is tool-owned
        metadata, never a middleware-side tool-name list.
        """
        metadata = getattr(tool, "metadata", None)
        return isinstance(metadata, dict) and metadata.get("clears_guardrail_blocks") is True

    @staticmethod
    def _clear_block_accumulators(gs: _TurnGuardrailState) -> None:
        """Forget every pathology signal accumulated against the OLD files.

        Clearing only the block sets would leave the exact-failure and
        no-progress counters behind: the first failure of the new candidate
        would immediately re-block the tool, and an old record could make the
        next read look stagnant. A successful source edit starts a fresh
        evaluation window, so the records and all counters go too. The
        per-turn warning budget and a HALT stay untouched.
        """
        gs.records.clear()
        gs.exact_failure_counts.clear()
        gs.same_tool_failure_counts.clear()
        gs.no_progress_counts.clear()
        gs.ping_pong_counts.clear()
        gs.arg_churn_variants.clear()
        gs.blocked_tools.clear()
        gs.blocked_signatures.clear()
        gs.blocked_tool_repeats.clear()
        gs.last_result_hash_by_tool.clear()
        gs.result_repetition_streaks.clear()
        gs.result_repetition_warned.clear()
        gs.signature_intercepts.clear()
        gs.result_intercepts.clear()
        gs.signature_last_call.clear()
        gs.result_last_call.clear()
        gs.last_signature = None
        gs.signature_streak = 0
        gs.last_pathology = None
        gs.recovery_mode = False
        gs.recovery_violation_count = 0

    def _evaluate(
        self,
        gs: _TurnGuardrailState,
        tool_name: str,
        args_hash: str,
        result_hash: str | None,
        is_error: bool,
        is_idempotent: bool,
        is_stagnant: bool,
        tool: Any | None = None,
        output_hash: str | None = None,
        tool_args: dict[str, Any] | None = None,
    ) -> GuardrailAction:
        """Run the ordered pathology chain and merge its escalations.

        Each detector owns one pathology (its state mutations included); this
        method only prepares the shared context, runs the registry in order and
        applies the terminal block/halt bookkeeping.
        """
        gs.last_pathology = None
        test_read = is_test_file_read(tool_name, tool_args)
        if not test_read:
            update_signature_streak(gs, tool_name, args_hash)

        if gs.halt_decision is not None:
            return GuardrailAction.HALT
        if tool_name in gs.blocked_tools:
            return GuardrailAction.BLOCK

        ctx = PathologyContext(
            gs=gs,
            config=self.config,
            tool_name=tool_name,
            args_hash=args_hash,
            result_hash=result_hash,
            is_error=is_error,
            is_idempotent=is_idempotent,
            is_stagnant=is_stagnant,
            tool=tool,
            output_hash=output_hash,
            test_read=test_read,
        )
        action = GuardrailAction.ALLOW
        for detector in PATHOLOGY_DETECTORS:
            action = _higher(action, detector.detect(ctx, action))

        signature_block = (
            gs.last_pathology is not None and gs.last_pathology[0] == "tool_repetition"
        )
        if action == GuardrailAction.HALT:
            gs.halt_decision = action
        elif action == GuardrailAction.BLOCK:
            pathology = gs.last_pathology[0] if gs.last_pathology is not None else ""
            count = gs.last_pathology[1] if gs.last_pathology is not None else 1
            if signature_block:
                sig = signature(tool_name, args_hash)
                gs.signature_intercepts.setdefault(sig, max(1, count))
                gs.signature_last_call.setdefault(sig, gs.turn_tool_calls)
                logger.debug(
                    "ToolGuardrails signature intercept set: turn={} sig={} intercept={}",
                    gs.turn_tool_calls,
                    sig,
                    gs.signature_intercepts[sig],
                )
            else:
                # A signature block is narrower than a tool block (other
                # argument variants stay available); every other BLOCK closes
                # the tool.
                gs.blocked_tools.add(tool_name)
                if output_hash is not None:
                    res_key = f"{tool_name}:{output_hash}"
                    no_progress_key = f"{tool_name}:{result_hash}" if result_hash else ""
                    fallback_count = (
                        gs.no_progress_counts.get(no_progress_key, 1) if no_progress_key else 1
                    )
                    gs.result_intercepts.setdefault(
                        res_key, max(1, count if pathology else fallback_count)
                    )
                    gs.result_last_call.setdefault(res_key, gs.turn_tool_calls)
                    logger.debug(
                        "ToolGuardrails result intercept set: turn={} key={} intercept={}",
                        gs.turn_tool_calls,
                        res_key,
                        gs.result_intercepts[res_key],
                    )
        return action

    @staticmethod
    def _pathology_label(kind: str) -> str:
        if kind == "ping_pong":
            return "ping-pong loop"
        if kind == "argument_churn":
            return "argument churn"
        if kind == "result_repetition":
            return "repeated identical result"
        return "repeated identical call"

    @staticmethod
    def _warning_message(tool_name: str, pathology: str, count: int, limit: int) -> str:
        return (
            f"⚠ Tool [{tool_name}] {pathology} detected ({count}/{limit}). "
            "Consider using a different approach or tool. "
            "If you keep repeating, this tool may be blocked."
        )

    @staticmethod
    def _block_message(tool_name: str, pathology: str, count: int, limit: int) -> str:
        return (
            f"🚫 Tool [{tool_name}] has been BLOCKED due to {pathology} "
            f"({count} occurrences, limit: {limit}). "
            "Execution skipped. You MUST use a different approach."
        )

    @staticmethod
    def _halt_message(tool_name: str, pathology: str) -> str:
        return (
            f"🔴 Agent halted: tool [{tool_name}] triggered circuit breaker "
            f"due to {pathology}. The entire turn is being terminated "
            "to prevent an infinite loop."
        )

    @staticmethod
    def _before_agent_impl(state: AgentState) -> None:
        session_id: str = state.get("session_id", "")
        if not session_id.strip():
            raise RuntimeError("ToolGuardrails: session_id is required")
        state_register_mem.set_state(session_id, _GUARDRAIL_STATE_KEY, _TurnGuardrailState())

    def _halted_terminal(self, state: AgentState) -> AIMessage | None:
        """End the turn for real once the breaker halted it.

        The HALT decision only answered with a ToolMessage that CLAIMED the turn
        was terminated; nothing stopped the model, so a thinking model kept
        re-emitting the same call and burned the whole budget (measured: 161
        halt messages in one turn). A terminal AIMessage without tool calls ends
        the graph loop, the same contract the token budget relies on.
        """
        session_id = self._get_session_id(state)
        if not session_id:
            return None
        state_obj = self._get_state(session_id)
        if state_obj.halt_decision is None:
            return None
        return AIMessage(
            content=(
                "[SYSTEM] The turn was halted by the tool-loop circuit breaker. "
                "Stop calling tools and report what was accomplished."
            )
        )

    @override
    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[Any]],
    ) -> ModelResponse[Any] | AIMessage:
        terminal = self._halted_terminal(request.state)
        if terminal is not None:
            return terminal
        return handler(request)

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any] | AIMessage:
        terminal = self._halted_terminal(request.state)
        if terminal is not None:
            return terminal
        return await handler(request)

    @override
    def before_agent(self, state: AgentState, runtime: Runtime[ContextT]) -> dict[str, Any] | None:
        logger.bind(middleware=type(self).__name__).debug("before_agent hook fired")
        self._before_agent_impl(state)
        return None

    @override
    async def abefore_agent(
        self, state: AgentState, runtime: Runtime[ContextT]
    ) -> dict[str, Any] | None:
        logger.bind(middleware=type(self).__name__).debug("abefore_agent hook fired")
        self._before_agent_impl(state)
        return None

    def _wrap_tool_call_impl(
        self,
        request: ToolCallRequest,
        result: ToolMessage,
    ) -> ToolMessage:
        session_id = self._get_session_id(request.state)
        # The whole read-modify-write runs under the session's lock (parallel
        # tool calls share one state object — see _state_lock).
        with self._state_lock(session_id):
            return self._wrap_tool_call_locked(request, result, session_id)

    def _wrap_tool_call_locked(
        self,
        request: ToolCallRequest,
        result: ToolMessage,
        session_id: str,
    ) -> ToolMessage:
        gs = self._get_state(session_id)
        tool_name: str = request.tool_call.get("name", "unknown")
        tool_args: dict[str, Any] = request.tool_call.get("args", {})
        args_digest = args_hash(tool_args)
        is_idempotent = self._is_idempotent(tool_name, request.tool, tool_args)

        is_error = str(getattr(result, "status", "")).lower() == "error"
        result_content = str(result.content) if result.content else ""
        output_hash = self._result_hash(result_content) if not is_error else None
        if output_hash is not None:
            res_key = f"{tool_name}:{output_hash}"
            gs.result_last_call[res_key] = gs.turn_tool_calls
            logger.debug(
                "ToolGuardrails result tick: turn={} key={} last_call={}",
                gs.turn_tool_calls,
                res_key,
                gs.turn_tool_calls,
            )
        result_hash = output_hash if is_idempotent else None

        if not is_error and self._clears_blocks_on_progress(request.tool):
            # Real progress (a successful source edit) makes the old probes
            # stale; release the blocks so the agent can verify the new edit.
            # Do NOT clear on a repeated edit signature: an identical patch
            # (or an A<->B edit cycle) would otherwise wipe the repetition
            # history on every success and loop until the iteration budget.
            edit_sig = signature(tool_name, args_digest)
            repeated_edit = edit_sig in gs.edit_signatures
            if not repeated_edit:
                self._clear_block_accumulators(gs)
                gs.edit_signatures.append(edit_sig)
                if len(gs.edit_signatures) > 32:
                    del gs.edit_signatures[:-32]
                logger.debug(
                    "ToolGuardrails source edit cleared stale blocks: turn={} sig={}",
                    gs.turn_tool_calls,
                    edit_sig,
                )
            else:
                logger.debug(
                    "ToolGuardrails repeated source edit kept guard history: turn={} sig={}",
                    gs.turn_tool_calls,
                    edit_sig,
                )

        is_stagnant = False
        if output_hash is not None:
            for rec in reversed(gs.records):
                if rec.name == tool_name and rec.output_hash == output_hash:
                    is_stagnant = True
                    break

        gs.records.append(
            _ToolCallRecord(
                name=tool_name,
                args_hash=args_digest,
                is_error=is_error,
                result_hash=result_hash,
                output_hash=output_hash,
                is_stagnant=is_stagnant,
            )
        )
        if len(gs.records) > _MAX_RECORDS:
            gs.records = gs.records[-_MAX_RECORDS:]

        action = self._evaluate(
            gs,
            tool_name,
            args_digest,
            result_hash,
            is_error,
            is_idempotent,
            is_stagnant,
            tool=request.tool,
            output_hash=output_hash,
            tool_args=request.tool_call.get("args", {}) or {},
        )
        self._save_state(session_id, gs)

        reason = gs.last_pathology[0] if gs.last_pathology is not None else "repetition"
        _record_guardrail_event(session_id, action, tool_name, reason)

        if action == GuardrailAction.HALT:
            logger.error("ToolGuardrails HALT: session={} tool={}", session_id, tool_name)
            if gs.recovery_mode:
                halt_msg = self._halt_message(tool_name, "recovery mode violation limit exceeded")
            elif gs.last_pathology is not None:
                halt_msg = self._halt_message(
                    tool_name, self._pathology_label(gs.last_pathology[0])
                )
            else:
                halt_msg = self._halt_message(tool_name, "excessive repetition")
            return ToolMessage(
                content=halt_msg,
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )

        if action == GuardrailAction.BLOCK:
            logger.error("ToolGuardrails BLOCK: session={} tool={}", session_id, tool_name)
            if gs.last_pathology is not None:
                kind, count, limit = gs.last_pathology
                pathology = self._pathology_label(kind)
            elif gs.recovery_mode:
                return ToolMessage(
                    content=(
                        f"⚠️ Tool [{tool_name}] blocked; recovery mode active — retry allowed "
                        f"once (violations: {gs.recovery_violation_count}/"
                        f"{self.config.recovery_max_violations})."
                    ),
                    tool_call_id=request.tool_call.get("id", ""),
                    name=tool_name,
                    status="error",
                )
            elif is_error:
                exact_key = f"{tool_name}:{args_digest}"
                exact_count = gs.exact_failure_counts.get(exact_key, 0)
                same_count = gs.same_tool_failure_counts.get(tool_name, 0)
                if same_count >= self.config.same_tool_failure_halt_after:
                    pathology = "same-tool failure accumulation"
                    limit = self.config.same_tool_failure_halt_after
                    count = same_count
                else:
                    pathology = "exact failure repetition"
                    limit = self.config.exact_failure_block_after
                    count = exact_count
            else:
                pathology = "idempotent no-progress"
                no_progress_key = f"{tool_name}:{result_hash}" if result_hash else ""
                count = gs.no_progress_counts.get(no_progress_key, 0)
                limit = self.config.no_progress_block_after

            block_content = (
                self._block_message(tool_name, pathology, count, limit)
                if is_error
                else NO_PROGRESS_BLOCK_MESSAGE
            )
            return ToolMessage(
                content=block_content,
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )

        if action == GuardrailAction.WARN:
            logger.warning("ToolGuardrails WARN: session={} tool={}", session_id, tool_name)
            if gs.last_pathology is not None:
                kind, count, limit = gs.last_pathology
                warning = self._warning_message(
                    tool_name, self._pathology_label(kind), count, limit
                )
            elif is_error:
                exact_key = f"{tool_name}:{args_digest}"
                exact_count = gs.exact_failure_counts.get(exact_key, 0)
                same_count = gs.same_tool_failure_counts.get(tool_name, 0)

                if exact_count >= self.config.exact_failure_warn_after:
                    warning = self._warning_message(
                        tool_name,
                        "exact failure repetition",
                        exact_count,
                        self.config.exact_failure_block_after,
                    )
                else:
                    warning = self._warning_message(
                        tool_name,
                        "same-tool failure accumulation",
                        same_count,
                        self.config.same_tool_failure_halt_after,
                    )
            else:
                no_progress_key = f"{tool_name}:{result_hash}" if result_hash else ""
                np_count = gs.no_progress_counts.get(no_progress_key, 0)
                warning = self._warning_message(
                    tool_name,
                    "idempotent no-progress",
                    np_count,
                    self.config.no_progress_block_after,
                )

            return ToolMessage(
                content=f"{result_content}\n\n{warning}",
                tool_call_id=result.tool_call_id,
                name=result.name,
                status=result.status,
            )

        return result

    def _decay_stale_intercepts(self, gs: _TurnGuardrailState) -> None:
        """Globally decay stale intercept counts by one per tool call.

        A target (same tool+args signature or same tool+result hash) whose
        last call count is more than STALE_INTERCEPT_DECAY_GAP behind the
        current turn total loses one intercept count on every new tool call;
        at zero the target is released for a later retry.
        """
        now = gs.turn_tool_calls
        for sig in list(gs.signature_intercepts):
            last = gs.signature_last_call.get(sig)
            if last is None or now - last <= STALE_INTERCEPT_DECAY_GAP:
                continue
            previous = gs.signature_intercepts[sig]
            remaining = previous - 1
            logger.debug(
                "ToolGuardrails signature decay: turn={} sig={} last_call={} intercept={}->{}",
                now,
                sig,
                last,
                previous,
                max(0, remaining),
            )
            if remaining <= 0:
                gs.signature_intercepts.pop(sig, None)
                gs.blocked_signatures.discard(sig)
                gs.signature_last_call.pop(sig, None)
                gs.blocked_tool_repeats.pop(f"signature:{sig}", None)
                logger.debug(
                    "ToolGuardrails signature intercept released: turn={} sig={}", now, sig
                )
            else:
                gs.signature_intercepts[sig] = remaining
        for res_key in list(gs.result_intercepts):
            last = gs.result_last_call.get(res_key)
            if last is None or now - last <= STALE_INTERCEPT_DECAY_GAP:
                continue
            previous = gs.result_intercepts[res_key]
            remaining = previous - 1
            logger.debug(
                "ToolGuardrails result decay: turn={} key={} last_call={} intercept={}->{}",
                now,
                res_key,
                last,
                previous,
                max(0, remaining),
            )
            if remaining <= 0:
                gs.result_intercepts.pop(res_key, None)
                gs.result_last_call.pop(res_key, None)
                tool_name, _, result_hash = res_key.partition(":")
                released_tool = False
                if not any(key.startswith(f"{tool_name}:") for key in gs.result_intercepts):
                    gs.blocked_tools.discard(tool_name)
                    gs.blocked_tool_repeats.pop(tool_name, None)
                    gs.result_repetition_streaks.pop(tool_name, None)
                    gs.last_result_hash_by_tool.pop(tool_name, None)
                    gs.result_repetition_warned.discard(tool_name)
                    released_tool = True
                if result_hash:
                    gs.no_progress_counts.pop(f"{tool_name}:{result_hash}", None)
                logger.debug(
                    "ToolGuardrails result intercept released: turn={} key={} tool_released={}",
                    now,
                    res_key,
                    released_tool,
                )
            else:
                gs.result_intercepts[res_key] = remaining

    def _tick_turn_tool_call(
        self, gs: _TurnGuardrailState, tool_name: str, args_digest: str
    ) -> None:
        """Advance the turn-wide tool-call counter, decay stale targets, refresh last-call."""
        gs.turn_tool_calls += 1
        self._decay_stale_intercepts(gs)
        sig = signature(tool_name, args_digest)
        gs.signature_last_call[sig] = gs.turn_tool_calls
        logger.debug(
            "ToolGuardrails call tick: turn={} tool={} signature={} last_call={} "
            "signature_intercepts={} result_intercepts={}",
            gs.turn_tool_calls,
            tool_name,
            sig,
            gs.turn_tool_calls,
            dict(gs.signature_intercepts),
            dict(gs.result_intercepts),
        )

    def _wrap_tool_call_precheck(
        self,
        request: ToolCallRequest,
    ) -> ToolMessage | None:
        """Pre-check guardrail state before calling the handler.

        Returns a blocking ToolMessage if the tool is halted/blocked, or None to proceed.
        """
        session_id = self._get_session_id(request.state)
        # Parallel tool calls in a step share one state object and hit this
        # pre-check without the post-check's lock (B29). Serialize the whole
        # read-modify-write here so concurrent calls cannot drop or double-count
        # turn_tool_calls / blocked_tool_repeats / halt_decision. The guarded
        # section is pure Python (no awaits inside).
        with self._state_lock(session_id):
            return self._wrap_tool_call_precheck_locked(request, session_id)

    def _wrap_tool_call_precheck_locked(
        self,
        request: ToolCallRequest,
        session_id: str,
    ) -> ToolMessage | None:
        """Locked body of :meth:`_wrap_tool_call_precheck`; caller holds _state_lock."""
        tool_name: str = request.tool_call.get("name", "unknown")
        gs = self._get_state(session_id)
        args_digest = args_hash(request.tool_call.get("args", {}) or {})
        self._tick_turn_tool_call(gs, tool_name, args_digest)

        if gs.halt_decision is not None:
            _record_guardrail_event(session_id, GuardrailAction.HALT, tool_name, "previous halt")
            return ToolMessage(
                content=self._halt_message(tool_name, "previous halt"),
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )

        if gs.blocked_signatures:
            blocked_sig = signature(tool_name, args_digest)
            if blocked_sig in gs.blocked_signatures:
                repeat_key = f"signature:{blocked_sig}"
                repeats = gs.blocked_tool_repeats.get(repeat_key, 0) + 1
                gs.blocked_tool_repeats[repeat_key] = repeats
                logger.debug(
                    "ToolGuardrails blocked signature retry: turn={} tool={} sig={} "
                    "repeat={} interrupt={} last_call={}",
                    gs.turn_tool_calls,
                    tool_name,
                    blocked_sig,
                    repeats,
                    gs.signature_intercepts.get(blocked_sig),
                    gs.signature_last_call.get(blocked_sig),
                )
                if repeats >= self.config.blocked_tool_halt_after:
                    gs.halt_decision = GuardrailAction.HALT
                    _record_guardrail_event(
                        session_id,
                        GuardrailAction.HALT,
                        tool_name,
                        "repeated calls to a blocked signature",
                    )
                    return ToolMessage(
                        content=self._halt_message(
                            tool_name, "repeated calls to a blocked signature"
                        ),
                        tool_call_id=request.tool_call.get("id", ""),
                        name=tool_name,
                        status="error",
                    )
                _record_guardrail_event(
                    session_id, GuardrailAction.BLOCK, tool_name, "repetition_block"
                )
                return ToolMessage(
                    content=NO_PROGRESS_BLOCK_MESSAGE,
                    tool_call_id=request.tool_call.get("id", ""),
                    name=tool_name,
                    status="error",
                )

        if self.config.recovery_mode_enabled and gs.recovery_mode and tool_name in gs.blocked_tools:
            # Recovery mode: release the blocked tool once so the retry goes
            # through full evaluation — release lives ONLY here (precheck).
            gs.blocked_tools.discard(tool_name)
            return None

        if tool_name in gs.blocked_tools:
            repeats = gs.blocked_tool_repeats.get(tool_name, 0) + 1
            gs.blocked_tool_repeats[tool_name] = repeats
            logger.debug(
                "ToolGuardrails blocked tool retry: turn={} tool={} repeats={} "
                "result_intercepts={}",
                gs.turn_tool_calls,
                tool_name,
                repeats,
                dict(gs.result_intercepts),
            )
            if repeats >= self.config.blocked_tool_halt_after:
                gs.halt_decision = GuardrailAction.HALT
                _record_guardrail_event(
                    session_id,
                    GuardrailAction.HALT,
                    tool_name,
                    "repeated calls to a blocked tool",
                )
                return ToolMessage(
                    content=self._halt_message(tool_name, "repeated calls to a blocked tool"),
                    tool_call_id=request.tool_call.get("id", ""),
                    name=tool_name,
                    status="error",
                )
            _record_guardrail_event(
                session_id, GuardrailAction.BLOCK, tool_name, "repetition_block"
            )
            return ToolMessage(
                content=NO_PROGRESS_BLOCK_MESSAGE,
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )

        return None

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage:
        logger.bind(middleware=type(self).__name__).debug("wrap_tool_call hook fired")
        blocked = self._wrap_tool_call_precheck(request)
        if blocked is not None:
            return blocked
        gate, hit_keyword, scope = self._high_risk.gate(request)
        if gate is not None:
            return gate
        self._high_risk.record_intent(request, scope)
        try:
            # The tool node below returns a ToolMessage; Command is only the
            # base signature's pass-through shape and is never produced here.
            result = cast("ToolMessage", handler(request))
        except BaseException:
            # A raising handler must not leave an ``in_flight`` row behind: the
            # next identical call in this process would be refused as running.
            self._high_risk.record_failure(request, scope, hit_keyword)
            raise
        self._high_risk.record_result(request, result, hit_keyword, scope)
        return self._wrap_tool_call_impl(request, result)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage:
        logger.bind(middleware=type(self).__name__).debug("awrap_tool_call hook fired")
        blocked = self._wrap_tool_call_precheck(request)
        if blocked is not None:
            return blocked
        gate, hit_keyword, scope = self._high_risk.gate(request)
        if gate is not None:
            return gate
        self._high_risk.record_intent(request, scope)
        try:
            result = cast("ToolMessage", await handler(request))
        except BaseException:
            self._high_risk.record_failure(request, scope, hit_keyword)
            raise
        self._high_risk.record_result(request, result, hit_keyword, scope)
        return self._wrap_tool_call_impl(request, result)
