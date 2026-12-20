"""Terminal constants: timeouts, refusal messages and command regexes."""

from __future__ import annotations

import re

from config.features import TOOLS_TIMEOUTS

TERMINAL_TIMEOUT = TOOLS_TIMEOUTS["terminal_timeout_seconds"]
#: Ceiling for a per-call ``timeout`` (see ``_resolve_timeout``).
TERMINAL_MAX_TIMEOUT = TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]


_PARTIAL_OUTPUT_CHARS = 5000
_PARTIAL_OUTPUT_HALF = 2500


_MSYS_HOLDER_TOKENS = ("bash", "sh.exe", "sleep", "dash", "zsh", "fish", "busybox")


_NETWORK_COMMAND_HEADS = frozenset(
    {"curl", "wget", "http", "https", "ssh", "scp", "sftp", "ping", "dig", "nslookup"}
)
_GIT_NETWORK_SUBCOMMANDS = frozenset(
    {"clone", "fetch", "pull", "push", "ls-remote", "remote", "submodule"}
)
_SHELL_SEGMENT_RE = re.compile(r"&&|\|\||[;|\n]")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_GLOBAL_ARG_RE = re.compile(r"^(?:-C|-c|--git-dir|--work-tree)$")


_PROXY_FAILURE_MARKERS = (
    "gnutls",
    "tls connection",
    "ssl",
    "proxy",
    "connect tunnel",
)
#: Proxy variables whose presence makes a retry worth attempting.
_PROXY_ENV_NAMES = ("http_proxy", "https_proxy", "all_proxy")


# Raised as a ToolException instead of returned, so handle_tool_error=True
# routes it through the error ToolMessage channel.
_BLOCKED_MESSAGE = "Blocked: unsafe command."

# HITL-gated commands: block outright (discard uncommitted work).
_HITL_DANGER_REGEX = re.compile(
    "|".join(
        [
            r"git\s+reset\s+--hard",
            r"git\s+checkout\s+(HEAD\s+)?--\s*\.",
            r"git\s+checkout\s+(HEAD\s+)?\.\s*$",
            r"git\s+checkout\s+HEAD\s+\.",
            r"git\s+restore\s+(\--staged\s+)?\.",
            r"git\s+restore\s+--source=HEAD\s+\.",
            r"git\s+clean\s+-[a-z]*fd",
        ]
    ),
    re.IGNORECASE,
)
_HITL_DANGER_MESSAGE = (
    "This command discards uncommitted changes in the working tree. "
    "Use write_file/patch_file to implement features instead of resetting."
)

# Sensitive-file access refusal: the model must go through read_file /
# external-path approval instead of reading credentials via shell.
_SENSITIVE_FILE_MESSAGE = (
    "Blocked: sensitive file access. Use the read_file tool so external paths go "
    "through the human approval gate instead of reading credentials or system "
    "files from the shell."
)

# Regex blacklist over the " && "-joined command string.
# Supersedes the old element-exact BLACKLIST set: "rm -rf /", "mkfs",
# "shutdown", "reboot" are all covered, plus the joined/chained variants the
# exact matcher missed (["echo ok", "rm -rf /"] was the defect).
DANGEROUS_COMMAND_REGEX = re.compile(
    "|".join(
        [
            r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-[a-z]*r)\s+[~-]?/?\s*$",
            r"rm\s+-[a-z]*r",
            r"mkfs",
            r"shutdown",
            r"reboot",
            # A separator only raises the bar for a RECURSIVE rm: `cd x && rm
            # -f docs/a.md` is ordinary cleanup, while `echo ok && rm -rf /`
            # stays blocked by the recursive alternative above and this one.
            r"(\||&&|;)\s*(rm\s+-[a-z]*r|shutdown|reboot|mkfs)",
        ]
    ),
    re.IGNORECASE,
)

# Sensitive-file regex list, matched case-insensitively against the
# joined command string after DANGEROUS_COMMAND_REGEX and before any spawn.
# This is a MITIGATION, not a barrier: renaming the reader (`dd`, `sed`,
# `python -c "open(...)"`, `$(< file)`), a variable, a shell glob, or a
# heredoc all bypass a literal regex. The real read barrier is the OS sandbox
# read-shield in sandbox_bwrap.py / sandbox_seatbelt.py.
_SENSITIVE_FILE_PATTERNS = [
    re.compile(
        r"\b(?:cat|head|tail|less|more)\s+.*?(/etc/(?:passwd|shadow|sudoers))\b", re.IGNORECASE
    ),
    re.compile(r"\b(?:cat|head|tail)\s+.*?\.env\b", re.IGNORECASE),
    re.compile(r"\bcp\s+.*?\.ssh/", re.IGNORECASE),
    re.compile(r"\bcurl\s+.*?-d\s+@.*?\.env\b", re.IGNORECASE),
    re.compile(r"\b(?:cat|head|tail)\s+.*?~/.ssh/", re.IGNORECASE),
    re.compile(r"\b(?:cat|head|tail)\s+.*?~/.aws/", re.IGNORECASE),
]


# ── Subagent writable_dirs: external-write detection ────────────────
#
# The OS sandbox restricts shell writes only when it is enabled. The
# application-level writable_dirs scope complements it (and substitutes for it
# when sandbox=OFF). These regexes catch the common shell write idioms so a
# redirected / copied / moved target outside the child's frozen scope is
# rejected BEFORE the command runs. This is a MITIGATION, not a barrier (variables,
# heredocs and program-internal writes bypass literal patterns); the OS sandbox
# and the post-run shadow-git evidence ledger remain the real guards.
_EXTERNAL_WRITE_PATTERNS = [
    # redirection: ``> path`` / ``>> path`` / ``2> path`` / ``&> path``
    re.compile(r"(?:^|[^0-9])(?:[0-9]?>>?|&>>?)\s*['\"]?([^\s'\"|;&<>]+)"),
    # cp / mv / install <src...> <dest>  (last non-flag token is the destination)
    re.compile(r"\b(?:cp|mv|install)\s+(?:-[A-Za-z0-9]+\s+)*\S+\s+['\"]?([^\s'\"|;&<>]+)\s*$"),
    # tee path
    re.compile(r"\btee\s+(?:-[A-Za-z0-9]*\s+)*['\"]?([^\s'\"|;&<>]+)"),
]

# Paths that are always safe to write (temp, device, null) and are NOT subject
# to the writable_dirs scope check — they are scratch, not project mutations.
_EXTERNAL_WRITE_EXCLUDE_PREFIXES = (
    "/tmp/",
    "/var/tmp/",
    "/dev/",
    "/proc/",
    "/sys/",
)

WRITABLE_DIRS_WRITE_MESSAGE = (
    "Command writes to a path outside your writable directories. "
    "Use a path within your allowed directories, or tell the parent agent so it "
    "can spawn a separate child with the needed access."
)
