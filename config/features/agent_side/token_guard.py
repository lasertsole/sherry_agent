"""MIN_MAX_TOKEN guard: enforces both agents' context window >= 200K."""

from __future__ import annotations

import os
from collections.abc import Mapping

MIN_REQUIRED_MAX_TOKEN: int = 200_000

#: Business floor for a per-request OUTPUT cap (distinct from the context
#: window floor above). Thinking-mode reasoning and the visible answer share
#: this budget, so anything below 8K truncates the reply.
MIN_MAX_OUTPUT_TOKEN: int = 8_192

#: Every role's token family: ``(env prefix, role label)``. MAIN is the main
#: agent; every other family belongs to a helper model (auxiliary/compression/
#: taskflow) or a subagent role. The same 200K floor applies to all of them.
ROLE_TOKEN_PREFIXES: tuple[tuple[str, str], ...] = (
    ("MAIN_LLM", "main"),
    ("AUXILIARY_LLM", "auxiliary"),
    ("TASKFLOW_LLM", "taskflow"),
    ("COMPRESSION_LLM", "compression"),
    ("EXECUTOR_LLM", "executor"),
    ("RESEARCHER_LLM", "researcher"),
    ("REVIEWER_LLM", "reviewer"),
    ("LIBRARIAN_LLM", "librarian"),
)

#: Roles whose windows must never exceed the main agent's (everything but MAIN).
SUBAGENT_TOKEN_PREFIXES: tuple[tuple[str, str], ...] = ROLE_TOKEN_PREFIXES[1:]


class TokenGuardError(RuntimeError):
    """Raised when a MAX_TOKEN env value is below the minimum."""


def _env_int(env: Mapping[str, str], key: str) -> int | None:
    """The integer value of *key*, or None when unset/empty."""
    raw = env.get(key, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise TokenGuardError(f"{key} must be an integer, got {raw!r}") from None


def main_window_caps(env: Mapping[str, str] | None = None) -> tuple[int | None, int | None]:
    """The main agent's ``(context_window, max_output)`` caps from env."""
    values = os.environ if env is None else env
    return (
        _env_int(values, "MAIN_LLM_MAX_TOKEN"),
        _env_int(values, "MAIN_LLM_MAX_OUTPUT_TOKEN"),
    )


def assert_main_dominates_subagents(env: Mapping[str, str] | None = None) -> None:
    """Raise unless the main agent's windows are >= every helper role's.

    A subagent may run a SMALLER window than the main agent, never a larger one:
    the parent's budget is the ceiling for everything it spawns. Comparisons use
    the CONFIGURED values only — an unset family follows the auxiliary model
    (whose own value is checked), and an unset main output cap means the provider
    default, so there is nothing explicit to compare against.
    """
    values = os.environ if env is None else env
    main_context, main_output = main_window_caps(values)
    if main_context is None:
        # The required-value guard owns the "main is unset" error; nothing to
        # compare a subagent against here.
        return
    for prefix, role in SUBAGENT_TOKEN_PREFIXES:
        context = _env_int(values, f"{prefix}_MAX_TOKEN")
        if context is not None and context > main_context:
            raise TokenGuardError(
                f"{prefix}_MAX_TOKEN = {context} exceeds MAIN_LLM_MAX_TOKEN = {main_context}; "
                f"the {role} role's context window must not exceed the main agent's. "
                f"Raise MAIN_LLM_MAX_TOKEN or lower {prefix}_MAX_TOKEN."
            )
        output = _env_int(values, f"{prefix}_MAX_OUTPUT_TOKEN")
        if output is not None and main_output is not None and output > main_output:
            raise TokenGuardError(
                f"{prefix}_MAX_OUTPUT_TOKEN = {output} exceeds "
                f"MAIN_LLM_MAX_OUTPUT_TOKEN = {main_output}; the {role} role's output "
                f"window must not exceed the main agent's."
            )


def assert_agent_windows_valid(env: Mapping[str, str] | None = None) -> None:
    """The one boot/spawn gate over every role's context and output windows.

    Reproduces the historical main/auxiliary semantics (an unset auxiliary
    value takes ``LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"]``, which is below
    the 200K floor) and adds the per-role families: a SET optional role key must
    meet both floors, and no subagent role may exceed the main agent.
    """
    values = os.environ if env is None else env
    # Lazy: config.features imports this module, so a top-level import cycles.
    from config.features import LLM_CLIENT_DEFAULTS

    main_context = _env_int(values, "MAIN_LLM_MAX_TOKEN")
    auxiliary_raw = _env_int(values, "AUXILIARY_LLM_MAX_TOKEN")
    auxiliary_context = (
        auxiliary_raw
        if auxiliary_raw is not None
        else int(LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"])
    )
    assert_max_token_valid("MAIN_LLM_MAX_TOKEN", main_context)
    assert_max_token_valid("AUXILIARY_LLM_MAX_TOKEN", auxiliary_context)
    assert_max_output_valid(
        "MAIN_LLM_MAX_OUTPUT_TOKEN", _env_int(values, "MAIN_LLM_MAX_OUTPUT_TOKEN")
    )
    assert_max_output_valid(
        "AUXILIARY_LLM_MAX_OUTPUT_TOKEN", _env_int(values, "AUXILIARY_LLM_MAX_OUTPUT_TOKEN")
    )
    # The remaining families are validated only when set: an unset one follows
    # the auxiliary model, whose value the two checks above already own.
    for prefix, _role in SUBAGENT_TOKEN_PREFIXES[1:]:
        context = _env_int(values, f"{prefix}_MAX_TOKEN")
        if context is not None:
            assert_max_token_valid(f"{prefix}_MAX_TOKEN", context)
        output = _env_int(values, f"{prefix}_MAX_OUTPUT_TOKEN")
        if output is not None:
            assert_max_output_valid(f"{prefix}_MAX_OUTPUT_TOKEN", output)
    assert_main_dominates_subagents(values)


def assert_max_token_valid(key: str, value: int | None) -> None:
    """Raise TokenGuardError if value is None or < MIN_REQUIRED_MAX_TOKEN.

    Args:
        key: The env var name (e.g. 'MAIN_LLM_MAX_TOKEN'), used in the error message.
        value: The parsed integer value, or None when unset.
    """
    if value is None:
        raise TokenGuardError(f"{key} is not set; must be >= {MIN_REQUIRED_MAX_TOKEN} (200K)")
    if value < MIN_REQUIRED_MAX_TOKEN:
        raise TokenGuardError(
            f"{key} = {value} is below the minimum {MIN_REQUIRED_MAX_TOKEN} (200K); "
            f"agent startup is blocked"
        )


def assert_max_output_valid(key: str, value: int | None) -> None:
    """Raise when a configured max-output cap is below the 8192 business floor.

    An UNSET value (``None``) is valid and means "do not send the field", so
    the provider applies its own default (M3).
    """
    if value is None:
        return
    if value < MIN_MAX_OUTPUT_TOKEN:
        raise TokenGuardError(
            f"{key} = {value} is below the minimum {MIN_MAX_OUTPUT_TOKEN} (8K); "
            "thinking-mode reasoning and the answer share this budget, so a "
            "smaller value truncates the reply"
        )
