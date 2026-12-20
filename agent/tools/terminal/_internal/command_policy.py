"""Pure command classification: network probes, git verbs, proxy retries."""

from __future__ import annotations

from .constants import (
    _ENV_ASSIGN_RE,
    _GIT_GLOBAL_ARG_RE,
    _GIT_NETWORK_SUBCOMMANDS,
    _NETWORK_COMMAND_HEADS,
    _PROXY_ENV_NAMES,
    _PROXY_FAILURE_MARKERS,
    _SHELL_SEGMENT_RE,
)


def _should_auto_background(command: str) -> bool:
    """Whether a timed-out command is adopted into the background instead of killed.

    ZCode's rule, narrowed to this tool's reality: a command that produced a
    live process worth keeping (anything but a bare ``sleep`` — waiting IS its
    job, so there is nothing to preserve) and that is not empty. Everything
    else — servers, builds, test suites, watch mode — keeps running and its
    output stays readable through ``terminal_bg``.
    """
    cmd = command.strip().lower()
    if not cmd:
        return False
    if cmd.startswith("sleep "):
        return False
    return True


#: Commands whose non-zero exit is a NETWORK/tool failure, not an ordinary
#: local iteration signal. They raise ToolException so ToolGuardrails sees
#: ``ToolMessage(status="error")``; local commands keep returning their output


def _command_text(command: str | list[str]) -> str:
    if isinstance(command, str):
        return command
    return " ".join(str(part) for part in command)


def _is_network_failure(command: str | list[str], exit_code: int) -> bool:
    """True when a non-zero command is a network probe worth counting as an error.

    A failing compiler/test is normal iteration and must return its output
    (status="success" from LangChain's perspective), while a failing
    curl/wget/git-remote is a dead probe that should feed ToolGuardrails'
    exact-failure counter. Shell operators split the line so ``cd x && curl ...``
    is recognized.
    """
    if exit_code == 0:
        return False
    for segment in _SHELL_SEGMENT_RE.split(_command_text(command)):
        tokens = segment.strip().split()
        while tokens:
            head = tokens[0]
            if _ENV_ASSIGN_RE.match(head):
                tokens = tokens[1:]
                continue
            if head in {"sudo", "command", "env", "nohup"}:
                tokens = tokens[1:]
                continue
            if head == "timeout":
                tokens = tokens[2:]
                continue
            break
        if not tokens:
            continue
        head = tokens[0].lower()
        if head in _NETWORK_COMMAND_HEADS:
            return True
        if head == "git":
            index = 1
            while index < len(tokens) and tokens[index].startswith("-"):
                if _GIT_GLOBAL_ARG_RE.match(tokens[index]):
                    index += 2
                else:
                    index += 1
            if index < len(tokens) and tokens[index].lower() in _GIT_NETWORK_SUBCOMMANDS:
                return True
    return False


#: Failure markers of a request that died THROUGH an inherited proxy. Measured
#: 2026-12-06: a host agent's loopback proxy answered a GitHub push with
#: ``gnutls_handshake() failed: The TLS connection was non-properly terminated``
#: while the same push succeeded with the proxy variables unset.
def _has_proxy_env(env: dict[str, str] | None) -> bool:
    """True when the child environment carries an HTTP(S) proxy setting."""
    if not env:
        return False
    lowered = {name.lower() for name in env}
    return any(name in lowered for name in _PROXY_ENV_NAMES)


def _is_git_network_command(command: str | list[str]) -> bool:
    """True for a ``git <network subcommand>`` call (any shell segment)."""
    for segment in _SHELL_SEGMENT_RE.split(_command_text(command)):
        tokens = segment.strip().split()
        while tokens:
            head = tokens[0]
            if _ENV_ASSIGN_RE.match(head):
                tokens = tokens[1:]
                continue
            if head in {"sudo", "command", "env", "nohup"}:
                tokens = tokens[1:]
                continue
            if head == "timeout":
                tokens = tokens[2:]
                continue
            break
        if not tokens or tokens[0].lower() != "git":
            continue
        index = 1
        while index < len(tokens) and tokens[index].startswith("-"):
            index += 2 if _GIT_GLOBAL_ARG_RE.match(tokens[index]) else 1
        if index < len(tokens) and tokens[index].lower() in _GIT_NETWORK_SUBCOMMANDS:
            return True
    return False


def _proxy_retry_worthy(
    command: str | list[str], env: dict[str, str] | None, failure_text: str
) -> bool:
    """A git network call failed through an inherited proxy: retry without it."""
    if not _is_git_network_command(command) or not _has_proxy_env(env):
        return False
    lowered = failure_text.lower()
    return any(marker in lowered for marker in _PROXY_FAILURE_MARKERS)


# Raised as a ToolException instead of returned, so handle_tool_error=True
