"""Sandbox guard mixin."""

from typing import Any

from langchain_core.tools import ToolException

from agent.tools.pub_base.sandbox import SandboxPolicy, read_policy


class SandboxGuardMixin:
    """Mixin for tools that accept a ``sandbox`` flag and enforce
    sandbox policy. Subclasses must provide a ``metadata`` attribute
    (inherited from ``langchain_core.tools.BaseTool``)."""

    def _tool_metadata(self) -> dict[str, Any]:
        """This tool's ``metadata`` mapping (``{}`` when unset or not a dict)."""
        raw = getattr(self, "metadata", None)
        return raw if isinstance(raw, dict) else {}

    def _deny_sandbox_bypass(self, sandbox: bool) -> None:
        """Guard sandbox=False calls: subagents are denied, REQUIRED denies all.

        Matrix cells (agent/tools/pub_base/sandbox.py docstring):
        - required + sandbox=False → DENIED (no approval path)
        - subagent scope + sandbox=False → DENIED (bypass is a main-session,
          human-approved decision only)
        - sandbox=True is never gated here.
        """
        if sandbox:
            return
        metadata = self._tool_metadata()
        scope = metadata.get("caller_scope", "main")
        if scope != "main":
            raise ToolException(
                f"Sandbox bypass requires main-session human approval; current scope={scope}"
            )
        if read_policy() is SandboxPolicy.REQUIRED:
            raise ToolException(
                "SANDBOX_POLICY=required denied non-sandboxed execution: "
                "sandbox=False requires manual approval from the main session"
            )

    def _deny_unsandboxed_degrade(self, sandbox: bool) -> None:
        """Refuse an AUTO degrade when the caller has no approval path.

        ``SANDBOX_POLICY=auto`` + no usable OS backend normally degrades to an
        unsandboxed run; the humanInTheLoop middleware raises the approval card
        for a MAIN turn, and headless main turns auto-deny it. A subagent or
        background caller has no such middleware, so it must refuse instead of
        silently falling back to the regex blacklist (the fail-closed half of
        the no-usable-backend gap — an unregistered platform, a missing
        binary, or a failing probe). ``OFF`` is an explicit operator choice and
        ``REQUIRED`` already raises from ``get_backend``.

        ONE exception: a child spawned from a session the user put in full
        access (``hitl:session_yolo``) carries ``metadata["sandbox_operator"]``
        — the user already removed the approval gate for that session's work,
        so the child inherits the same choice instead of deadlocking the
        delegated workflow (measured: every child command refused while the
        main agent could run it, so TaskFlow dispatch was unusable).
        """
        if not sandbox or read_policy() is not SandboxPolicy.AUTO:
            return
        metadata = self._tool_metadata()
        scope = metadata.get("caller_scope", "main")
        if scope == "main":
            return
        if metadata.get("sandbox_operator"):
            # Inherited from the ROOT session's full-access mode (stamped at
            # spawn): the operator is in scope by prior explicit choice.
            return
        from agent.tools.pub_base.sandbox import sandbox_effective

        if sandbox_effective(True):
            return
        raise ToolException(
            "Sandboxed execution refused: SANDBOX_POLICY=auto and no OS sandbox backend is "
            f"available on this host, while caller_scope={scope} has no operator approval path. "
            "Install bubblewrap (Linux) or use macOS Seatbelt; set SANDBOX_POLICY=off only as a "
            "deliberate operator choice."
        )
