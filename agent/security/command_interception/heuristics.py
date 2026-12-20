"""Built-in heuristics for command interception.

The legacy regex tables (``HARDLINE_PATTERNS`` / ``DANGEROUS_PATTERNS``) live
here as the single source of truth; ``humanInTheLoop/detection.py`` re-exports
them for compatibility.  Evaluation is argv-aware first (long options, option
order and quoted arguments are handled correctly) and only falls back to the
text signatures for embedded executors (shells, ssh, interpreters, SQL clients)
and parser failures.
"""

from __future__ import annotations

import re

from .parser import ParseResult, Segment
from .types import CommandContext, Decision, Finding, RiskTier

# ── Hardline blocklist (unconditional, no bypass) ──────────────────────

HARDLINE_PATTERNS: list[re.Pattern[str]] = [
    # Matches: rm -rf /, rm -rf --no-preserve-root, rm -rf C:\
    # Blocked unconditionally — system-destroying operations.
    re.compile(r"\brm\s+(-[a-zA-Z]*f[a-zA-Z]*\s+(/|[A-Z]:\\)|--no-preserve-root)", re.IGNORECASE),
    re.compile(r"\bmkfs\b", re.IGNORECASE),
    re.compile(r"\bdd\s+if=.*of=/dev/", re.IGNORECASE),
    re.compile(r"\b(sudo\s+)?shutdown\b", re.IGNORECASE),
    re.compile(r"\b(sudo\s+)?reboot\b", re.IGNORECASE),
    re.compile(r":\(\)\s*\{\s*:\s*\|\s*:&?\s*\}", re.IGNORECASE),
    re.compile(r"\bfork\s*\(?\s*\)\s*\{", re.IGNORECASE),
    re.compile(r"\bchmod\s+(-R\s+)?777\s+/", re.IGNORECASE),
    re.compile(r"\bchown\s+(-R\s+)?\S+\s+/", re.IGNORECASE),
    re.compile(r">\s*/dev/sd[a-z]", re.IGNORECASE),
    re.compile(r"\bsysctl\s+-w\s", re.IGNORECASE),
    re.compile(r"\biptables\s+-F\b", re.IGNORECASE),
]  # fmt: skip

# ── Dangerous pattern detection (47+ patterns) ────────────────────────

# DANGEROUS_PATTERNS: 47+ regex/tag pairs.
# Each entry is (compiled_regex, human_readable_tag).
# Tags are used in ApprovalResult.pattern_key for allowlist tracking.
DANGEROUS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*)", re.IGNORECASE
        ),
        "rm_recursive_force",
    ),
    (
        re.compile(r"\brm\s+(-[a-zA-Z]*r[a-zA-Z]*|-[a-zA-Z]*r[a-zA-Z]*)\s+", re.IGNORECASE),
        "rm_recursive",
    ),
    (re.compile(r"\bchmod\s+(000|777|666)\b", re.IGNORECASE), "chmod_dangerous"),
    (re.compile(r"\bchown\s+(-R\s+)?.*\s+/", re.IGNORECASE), "chown_recursive_root"),
    (re.compile(r"\bgit\s+push\s+(--force|-f)\b", re.IGNORECASE), "git_force_push"),
    (re.compile(r"\bgit\s+push\s+.*--delete\b", re.IGNORECASE), "git_delete_remote"),
    (re.compile(r"\bgit\s+reset\s+--hard\b", re.IGNORECASE), "git_reset_hard"),
    (re.compile(r"\bgit\s+clean\s+-fdx\b", re.IGNORECASE), "git_clean_force"),
    (re.compile(r"\bgit\s+checkout\s+--\s*\.\s*$", re.IGNORECASE), "git_checkout_discard_all"),
    (re.compile(r"\bDROP\s+(TABLE|DATABASE|SCHEMA)\b", re.IGNORECASE), "sql_drop"),
    (re.compile(r"\bTRUNCATE\s+TABLE?\b", re.IGNORECASE), "sql_truncate"),
    (re.compile(r"\bDELETE\s+FROM\b", re.IGNORECASE), "sql_delete_no_where"),
    (re.compile(r"\bALTER\s+TABLE\b", re.IGNORECASE), "sql_alter"),
    (re.compile(r"\bcurl\s+.*\|\s*(ba)?sh\b", re.IGNORECASE), "curl_pipe_sh"),
    # SSRF by hand: the network guard cannot see inside a shell command, so the
    # cloud metadata endpoints (a credential read that the model would then
    # summarize back) need a pattern here. Approval, not a block — a legitimate
    # diagnostics session may talk to a local metadata stub.
    (
        re.compile(
            # ``[^\n]`` rather than ``[^|;]``: a metadata read can hide behind a
            # separator inside a `-c` payload (`import x; urlopen(...)`), and this
            # rule asks for approval rather than parsing the command.
            r"\b(curl|wget|python|python3)\b[^\n]{0,200}"
            r"(169\.254\.169\.254|metadata\.google\.internal|metadata\.azure\.com"
            r"|100\.100\.100\.200|fd00:ec2::254)",
            re.IGNORECASE,
        ),
        "cloud_metadata_ssrf",
    ),
    # Written (not read) requests to loopback: the shape that turns a local
    # service into a confused deputy. Plain `curl http://127.0.0.1/health` stays
    # ungated, because asking for approval on every local probe would train the
    # operator to click through.
    (
        re.compile(
            r"\b(curl|wget)\b[^|;]*(?:"
            r"(?:-X\s*POST|-d\b|--data\b|--data-raw\b|--data-binary\b|--post-data\b"
            r"|-F\b|--form\b)[^|;]*"
            r"(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)"
            r"|(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)[^|;]*"
            r"(?:-X\s*POST|-d\b|--data\b|--data-raw\b|--data-binary\b|--post-data\b"
            r"|-F\b|--form\b)"
            r")",
            re.IGNORECASE,
        ),
        "loopback_write_ssrf",
    ),
    (re.compile(r"\bwget\s+.*\|\s*(ba)?sh\b", re.IGNORECASE), "wget_pipe_sh"),
    (re.compile(r"\b(?:npm|npx|yarn)\s+publish\b", re.IGNORECASE), "npm_publish"),
    (re.compile(r"\b(?:pip|pip3|python\s+-m\s+pip)\s+install\s+", re.IGNORECASE), "pip_install"),
    (re.compile(r"\beval\s+\$?\(?\s*(curl|wget)", re.IGNORECASE), "eval_remote_exec"),
    (re.compile(r"\bwget\s+.*\s+&&\s+\w*bash\b", re.IGNORECASE), "wget_then_bash"),
    (
        re.compile(r"\bsudo\s+(?:npm|npx|yarn|pip|pip3)\s+install\b", re.IGNORECASE),
        "sudo_pkg_install",
    ),
    (
        re.compile(r"\bdocker\s+run\s+.*(?:--privileged|-v\s+/:/|--volume\s+/:/)", re.IGNORECASE),
        "docker_privileged_host_mount",
    ),
    (re.compile(r"\bdocker\s+(rm|rmi)\s+(-f|--force)", re.IGNORECASE), "docker_force_remove"),
    (re.compile(r"\bdocker\s+system\s+prune\s+(-a|--all)", re.IGNORECASE), "docker_prune_all"),
    (re.compile(r"\bkubectl\s+delete\s+", re.IGNORECASE), "kubectl_delete"),
    (re.compile(r"\bpip\s+uninstall\s+", re.IGNORECASE), "pip_uninstall"),
    (re.compile(r"\bsudo\s+rm\b", re.IGNORECASE), "sudo_rm"),
    (re.compile(r"\bsudo\s+chmod\b", re.IGNORECASE), "sudo_chmod"),
    (re.compile(r"\bsudo\s+chown\b", re.IGNORECASE), "sudo_chown"),
    (re.compile(r"\bsudo\s+tee\b", re.IGNORECASE), "sudo_tee_overwrite"),
    (re.compile(r"\bmv\s+.*\s+/dev/null\b", re.IGNORECASE), "mv_dev_null"),
    (re.compile(r"\bcp\s+.*\s+/dev/null\b", re.IGNORECASE), "cp_dev_null"),
    (re.compile(r"\bsystemctl\s+(stop|disable|restart)\s+", re.IGNORECASE), "systemctl_stop"),
    (re.compile(r"\bservice\s+\w+\s+stop\b", re.IGNORECASE), "service_stop"),
    (re.compile(r"\bkill\s+(-9|-KILL)\s+", re.IGNORECASE), "kill_9"),
    (re.compile(r"\bkillall\s+", re.IGNORECASE), "killall"),
    (re.compile(r"\bpkill\s+(-9|-KILL)?\s+", re.IGNORECASE), "pkill"),
    (re.compile(r"\btaskkill\s+(/F|/IM)\b", re.IGNORECASE), "taskkill_force"),
    (re.compile(r"\breg(?:edit)?\s+", re.IGNORECASE), "registry_edit"),
    (re.compile(r"\bformat\s+[A-Z]:\\", re.IGNORECASE), "format_drive"),
    (re.compile(r"\bnet\s+(user|localgroup)\s+", re.IGNORECASE), "net_user_modify"),
    (re.compile(r"\bschtasks\s+/(create|delete|change)\b", re.IGNORECASE), "scheduled_task_modify"),
    (re.compile(r"\bpowercfg\b", re.IGNORECASE), "power_config"),
    (re.compile(r"\bbcdedit\b", re.IGNORECASE), "boot_config"),
    (re.compile(r"\bDISM\b", re.IGNORECASE), "dism_modify"),
    (re.compile(r"\bsfc\s+/scannow\b", re.IGNORECASE), "system_file_check"),
    (re.compile(r"\bwbadmin\s+", re.IGNORECASE), "backup_admin"),
    (re.compile(r"\bdiskpart\b", re.IGNORECASE), "disk_partition"),
    (re.compile(r"\bSet-ExecutionPolicy\b", re.IGNORECASE), "ps_execution_policy"),
    (re.compile(r"\bInvoke-WebRequest\b", re.IGNORECASE), "ps_web_request"),
    (re.compile(r"\bStart-Process\b", re.IGNORECASE), "ps_start_process"),
    (re.compile(r"\bRemove-Item\s+(-Recurse|-Force)", re.IGNORECASE), "ps_remove_item"),
    (re.compile(r"\bStop-Process\s+-Force\b", re.IGNORECASE), "ps_stop_process"),
    (re.compile(r"\bnetsh\b", re.IGNORECASE), "network_shell"),
    (re.compile(r"\bapt\s+(remove|purge)\s+", re.IGNORECASE), "apt_remove"),
    (re.compile(r"\byum\s+remove\s+", re.IGNORECASE), "yum_remove"),
    (re.compile(r"\bpacman\s+-R\s+", re.IGNORECASE), "pacman_remove"),
    (re.compile(r"\bsnap\s+remove\s+", re.IGNORECASE), "snap_remove"),
    (
        re.compile(r"\bENV\s+\w*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)\s*=", re.IGNORECASE),
        "env_secret_set",
    ),
    (
        re.compile(r"\bexport\s+\w*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)\s*=", re.IGNORECASE),
        "export_secret",
    ),
]


# ── Risk classification of legacy tags ───────────────────────────────────

_CRITICAL_TAGS = frozenset(
    {
        "git_force_push",
        "git_delete_remote",
        "git_reset_hard",
        "git_clean_force",
        "git_checkout_discard_all",
        "sql_drop",
        "sql_truncate",
        "sql_delete_no_where",
        "sql_alter",
        "curl_pipe_sh",
        "wget_pipe_sh",
        "eval_remote_exec",
        "wget_then_bash",
        "cloud_metadata_ssrf",
        "loopback_write_ssrf",
        "npm_publish",
        "rm_recursive_force",
        "format_drive",
        "disk_partition",
    }
)

#: Programs whose quoted arguments are still executable/remote code, so the
#: legacy text signatures scan the raw segment (not the quote-stripped one).
_EMBEDDED_EXECUTORS = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "dash",
        "fish",
        "ksh",
        "mksh",
        "ssh",
        "eval",
        "python",
        "python3",
        "py",
        "node",
        "nodejs",
        "perl",
        "ruby",
        "php",
        "pwsh",
        "powershell",
        "powershell.exe",
        "pwsh.exe",
        "cmd",
        "cmd.exe",
        "su",
        "docker",
        "kubectl",
        "xargs",
        "psql",
        "mysql",
        "mariadb",
        "sqlite3",
        "curl",
        "wget",
    }
)

_FORK_BOMB_RE = re.compile(r":\(\)\s*\{\s*:\s*\|\s*:&?\s*\}|\bfork\s*\(?\s*\)\s*\{", re.IGNORECASE)
_DEVICE_REDIR_RE = re.compile(
    r"^/dev/(?:sd[a-z]|nvme\d|hd[a-z]|vd[a-z]|xvd[a-z]|mmcblk\d|disk\d)", re.IGNORECASE
)
_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")
_REDIR_TOKENS = (">", ">>", ">|", "&>", "&>>", "2>", "1>", "2>>", "1>>")


def basename(prog: str) -> str:
    """Lower-cased executable basename, tolerant of POSIX/Windows separators."""
    return prog.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _strip_quoted(text: str) -> str:
    """Drop quoted spans while leaving unquoted command text intact."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(" ")
            i += 1
            continue
        if ch == "\\" and i + 1 < len(text):
            out.append(ch)
            out.append(text[i + 1])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_opts(args: list[str] | tuple[str, ...]) -> tuple[list[str], list[str]]:
    opts: list[str] = []
    vals: list[str] = []
    passthrough = False
    for a in args:
        if not passthrough and a == "--":
            passthrough = True
            continue
        if not passthrough and a.startswith("-") and a != "-":
            opts.append(a)
        else:
            vals.append(a)
    return opts, vals


def _short_flags(opts: list[str]) -> set[str]:
    letters: set[str] = set()
    for o in opts:
        if o.startswith("-") and not o.startswith("--"):
            letters.update(o[1:].lower())
    return letters


def _has_long(opts: list[str], *names: str) -> bool:
    wanted = {n.lower() for n in names}
    return any(o.lower() in wanted for o in opts)


def _add(
    out: list[Finding],
    *,
    tag: str,
    risk: RiskTier,
    decision: Decision,
    reason: str,
    segment: str = "",
    index: int = -1,
    heuristic_id: str | None = None,
) -> None:
    out.append(
        Finding(
            heuristic_id=heuristic_id or tag,
            tag=tag,
            decision=decision,
            risk=risk,
            reason=reason,
            segment=segment,
            segment_index=index,
        )
    )


def _abs_root_target(target: str) -> bool:
    return target.startswith("/") or bool(_DRIVE_ABS_RE.match(target))


def _eval_rm(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    opts, vals = _split_opts(words[1:])
    flags = _short_flags(opts)
    force = "f" in flags or _has_long(opts, "--force")
    recursive = "r" in flags or _has_long(opts, "--recursive")
    no_preserve = _has_long(opts, "--no-preserve-root")
    targets = vals
    if no_preserve or (force and any(_abs_root_target(t) for t in targets)):
        _add(
            out,
            tag="rm_root",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason="rm with force on an absolute/root target",
            segment=seg,
            index=idx,
        )
        return
    if recursive and force:
        _add(
            out,
            tag="rm_recursive_force",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="rm recursive force",
            segment=seg,
            index=idx,
        )
    elif recursive:
        _add(
            out,
            tag="rm_recursive",
            risk=RiskTier.NORMAL,
            decision=Decision.PROMPT,
            reason="rm recursive",
            segment=seg,
            index=idx,
        )


def _eval_dd(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    for token in words[1:]:
        if token.lower().startswith("of=/dev/"):
            _add(
                out,
                tag="dd_device",
                risk=RiskTier.HARDLINE,
                decision=Decision.FORBIDDEN,
                reason="dd writes directly to a device",
                segment=seg,
                index=idx,
            )
            return


def _eval_chmod(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    opts, vals = _split_opts(words[1:])
    if not vals:
        return
    mode, targets = vals[0], vals[1:]
    if mode in ("777", "0777") and any(_abs_root_target(t) for t in targets):
        _add(
            out,
            tag="chmod_root",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason="chmod 777 on an absolute/root target",
            segment=seg,
            index=idx,
        )
        return
    if mode in ("000", "777", "666", "0777", "0666"):
        _add(
            out,
            tag="chmod_dangerous",
            risk=RiskTier.NORMAL,
            decision=Decision.PROMPT,
            reason="dangerous chmod mode",
            segment=seg,
            index=idx,
        )


def _eval_chown(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    _opts, vals = _split_opts(words[1:])
    # chown [opts] owner[:group] target; old hardline matched any absolute target.
    if len(vals) >= 2 and _abs_root_target(vals[-1]):
        _add(
            out,
            tag="chown_root",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason="chown on an absolute/root target",
            segment=seg,
            index=idx,
        )


def _eval_redirect(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    for pos, tok in enumerate(words[:-1]):
        if tok in _REDIR_TOKENS or tok.endswith(">"):
            target = words[pos + 1]
            if _DEVICE_REDIR_RE.match(target):
                _add(
                    out,
                    tag="redirect_blockdev",
                    risk=RiskTier.HARDLINE,
                    decision=Decision.FORBIDDEN,
                    reason="redirection to a block device",
                    segment=seg,
                    index=idx,
                )
                return


def _eval_sysctl(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    if any(w.lower() == "-w" or w.lower().startswith("--write") for w in words[1:]):
        _add(
            out,
            tag="sysctl_write",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason="sysctl -w changes kernel state",
            segment=seg,
            index=idx,
        )


def _eval_iptables(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    if any(w in ("-F", "--flush") for w in words[1:]):
        _add(
            out,
            tag="iptables_flush",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason="iptables flush",
            segment=seg,
            index=idx,
        )


def _git_subcommand(args: list[str]) -> tuple[str, list[str]]:
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a.lower(), args[i + 1 :]
    return "", []


def _eval_git(words: tuple[str, ...], idx: int, seg: str, out: list[Finding]) -> None:
    sub, rest = _git_subcommand(list(words[1:]))
    low = [x.lower() for x in rest]
    if sub == "push":
        if "--delete" in low or "-d" in low:
            _add(
                out,
                tag="git_delete_remote",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="git push deletes a remote ref",
                segment=seg,
                index=idx,
            )
        elif any(
            x in ("--force", "-f", "--force-with-lease") or x.startswith("--force-with-lease=")
            for x in low
        ):
            _add(
                out,
                tag="git_force_push",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="git push force rewrites shared history",
                segment=seg,
                index=idx,
            )
    elif sub == "reset" and "--hard" in low:
        _add(
            out,
            tag="git_reset_hard",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="git reset --hard discards uncommitted changes",
            segment=seg,
            index=idx,
        )
    elif sub == "checkout":
        discard = False
        if "--" in low:
            after = low[low.index("--") + 1 :]
            discard = "." in after or "./" in after
        elif low and low[-1] in (".", "./"):
            discard = True
        if discard:
            _add(
                out,
                tag="git_checkout_discard_all",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="git checkout discards working tree changes",
                segment=seg,
                index=idx,
            )
    elif sub == "restore":
        if "." in low or "./" in low or any(x.startswith("--source=head") for x in low):
            _add(
                out,
                tag="git_restore_dot",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="git restore discards working tree changes",
                segment=seg,
                index=idx,
            )
    elif sub == "clean":
        opts = [x for x in low if x.startswith("-")]
        force = any(x == "--force" or (not x.startswith("--") and "f" in x[1:]) for x in opts)
        dirs = any(
            x in ("--directories",) or (not x.startswith("--") and "d" in x[1:]) for x in opts
        )
        if force and dirs:
            _add(
                out,
                tag="git_clean_fd",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="git clean removes untracked files",
                segment=seg,
                index=idx,
            )


def _eval_windows(
    words: tuple[str, ...], prog: str, idx: int, seg: str, ctx: CommandContext, out: list[Finding]
) -> None:
    args = list(words[1:])
    low_args = [a.lower() for a in args]
    windows = ctx.platform == "windows" or ctx.shell.lower() in (
        "cmd",
        "cmd.exe",
        "powershell",
        "pwsh",
    )
    if windows and prog in ("del", "erase"):
        if any(a == "/f" or a.startswith("/f") for a in low_args):
            _add(
                out,
                tag="cmd_force_delete",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="cmd del /f force delete",
                segment=seg,
                index=idx,
            )
    if windows and prog in ("rd", "rmdir"):
        if any(a in ("/s",) or a.startswith("/s") for a in low_args) and any(
            a in ("/q",) or a.startswith("/q") for a in low_args
        ):
            _add(
                out,
                tag="cmd_force_delete",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="cmd rd /s /q recursive quiet delete",
                segment=seg,
                index=idx,
            )
    if prog in ("remove-item", "ri") or (windows and prog in ("rm", "del")):
        # PowerShell-style flags (-Force / -Recurse), distinct from POSIX -rf.
        force = any(a in ("-force", "-fo") or a.startswith("-force") for a in low_args)
        recurse = any(a in ("-recurse", "-r") or a.startswith("-recurse") for a in low_args)
        if force or recurse:
            _add(
                out,
                tag="ps_force_delete",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="PowerShell Remove-Item force/recurse",
                segment=seg,
                index=idx,
            )
    url_exec_progs = ("start-process", "start", "saps", "invoke-item", "ii")
    if prog in url_exec_progs and any(("http://" in a or "https://" in a) for a in args):
        _add(
            out,
            tag="ps_url_exec",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="PowerShell/GUI URL execution",
            segment=seg,
            index=idx,
        )
    if prog in ("rundll32", "mshta", "explorer", "chrome", "msedge", "firefox", "iexplore"):
        raw_low = seg.lower()
        if "url.dll,fileprotocolhandler" in raw_low or any(
            ("http://" in a or "https://" in a) for a in args
        ):
            _add(
                out,
                tag="ps_url_exec",
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason="GUI URL execution",
                segment=seg,
                index=idx,
            )
    if "shellexecute" in seg.lower() and ("http://" in seg.lower() or "https://" in seg.lower()):
        _add(
            out,
            tag="ps_url_exec",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="ShellExecute URL execution",
            segment=seg,
            index=idx,
        )
    if windows and prog == "format" and args:
        _add(
            out,
            tag="format_drive",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="format a drive",
            segment=seg,
            index=idx,
        )
    if windows and prog == "diskpart":
        _add(
            out,
            tag="disk_partition",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="diskpart modifies partitions",
            segment=seg,
            index=idx,
        )


def _eval_argv(
    words: tuple[str, ...], prog: str, idx: int, seg: str, ctx: CommandContext, out: list[Finding]
) -> None:
    if prog == "rm":
        _eval_rm(words, idx, seg, out)
    elif prog == "dd":
        _eval_dd(words, idx, seg, out)
    elif prog.startswith("mkfs"):
        _add(
            out,
            tag="mkfs",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason="mkfs formats a filesystem",
            segment=seg,
            index=idx,
        )
    elif prog in ("shutdown", "reboot", "halt", "poweroff"):
        _add(
            out,
            tag="shutdown_reboot",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason=f"{prog} stops the system",
            segment=seg,
            index=idx,
        )
    elif prog == "chmod":
        _eval_chmod(words, idx, seg, out)
    elif prog == "chown":
        _eval_chown(words, idx, seg, out)
    elif prog in ("sysctl",):
        _eval_sysctl(words, idx, seg, out)
    elif prog.startswith("iptables"):
        _eval_iptables(words, idx, seg, out)
    elif prog == "git":
        _eval_git(words, idx, seg, out)
    elif prog == "cargo" and len(words) > 1 and words[1].lower() == "publish":
        _add(
            out,
            tag="publish",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="cargo publish releases a package",
            segment=seg,
            index=idx,
        )
    elif prog == "twine" and len(words) > 1 and words[1].lower() == "upload":
        _add(
            out,
            tag="publish",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT,
            reason="twine upload publishes a package",
            segment=seg,
            index=idx,
        )
    _eval_redirect(words, idx, seg, out)
    _eval_windows(words, prog, idx, seg, ctx, out)


def _scan_legacy(parse: ParseResult, ctx: CommandContext, out: list[Finding]) -> None:
    segments = parse.segments
    for idx, seg in enumerate(segments):
        if not seg.argv:
            continue
        prog = basename(seg.argv[0])
        scan_text = seg.raw if prog in _EMBEDDED_EXECUTORS else _strip_quoted(seg.raw)
        for pattern, tag in DANGEROUS_PATTERNS:
            if not pattern.search(scan_text):
                continue
            risk = RiskTier.CRITICAL if tag in _CRITICAL_TAGS else RiskTier.NORMAL
            _add(
                out,
                tag=tag,
                risk=risk,
                decision=Decision.PROMPT,
                reason=f"Dangerous pattern: {tag}",
                segment=seg.raw,
                index=idx,
                heuristic_id=tag,
            )
    # Cross-segment text signatures (e.g. `wget ... && bash x`) only match the
    # whole command; scan the raw string when an embedded executor is present.
    embedded = any(seg.argv and basename(seg.argv[0]) in _EMBEDDED_EXECUTORS for seg in segments)
    if embedded:
        cross_tags = {"wget_then_bash", "eval_remote_exec", "curl_pipe_sh", "wget_pipe_sh"}
        for pattern, tag in DANGEROUS_PATTERNS:
            if tag not in cross_tags or not pattern.search(parse.raw):
                continue
            risk = RiskTier.CRITICAL if tag in _CRITICAL_TAGS else RiskTier.NORMAL
            _add(
                out,
                tag=tag,
                risk=risk,
                decision=Decision.PROMPT,
                reason=f"Dangerous pattern: {tag}",
                segment=parse.raw,
                index=0 if segments else -1,
                heuristic_id=tag,
            )


def _scan_remote_pipes(segments: tuple[Segment, ...], out: list[Finding]) -> None:
    for prev, cur in zip(segments, segments[1:]):
        if cur.connector != "|":
            continue
        prev_prog = basename(prev.argv[0]) if prev.argv else ""
        cur_prog = basename(cur.argv[0]) if cur.argv else ""
        if prev_prog in ("curl", "wget") and cur_prog in (
            "sh",
            "bash",
            "zsh",
            "dash",
            "fish",
            "ksh",
            "busybox",
        ):
            tag = "curl_pipe_sh" if prev_prog == "curl" else "wget_pipe_sh"
            _add(
                out,
                tag=tag,
                risk=RiskTier.CRITICAL,
                decision=Decision.PROMPT,
                reason=f"{prev_prog} piped into a shell",
                segment=cur.raw,
                index=list(segments).index(cur),
            )


def evaluate_heuristics(parse: ParseResult, ctx: CommandContext) -> list[Finding]:
    """Return all built-in heuristic findings for one parsed command."""
    out: list[Finding] = []
    for idx, seg in enumerate(parse.segments):
        if not seg.argv:
            continue
        prog = basename(seg.argv[0])
        _eval_argv(seg.argv, prog, idx, seg.raw, ctx, out)
    _scan_remote_pipes(parse.segments, out)
    _scan_legacy(parse, ctx, out)

    if parse.truncated:
        tail = parse.truncated_tail
        _add(
            out,
            tag="truncated_command",
            risk=RiskTier.CRITICAL,
            decision=Decision.PROMPT_USER,
            reason="Command exceeded the parser segment limit; the unparsed tail needs confirmation",
            segment=tail or parse.raw,
            index=-1,
            heuristic_id="truncated_command",
        )
        if tail:
            seen_tags = {f.tag for f in out}
            for pattern, tag in DANGEROUS_PATTERNS:
                if tag in seen_tags or not pattern.search(tail):
                    continue
                risk = RiskTier.CRITICAL if tag in _CRITICAL_TAGS else RiskTier.NORMAL
                _add(
                    out,
                    tag=tag,
                    risk=risk,
                    decision=Decision.PROMPT,
                    reason=f"Dangerous pattern: {tag}",
                    segment=tail,
                    index=-1,
                    heuristic_id=tag,
                )
                seen_tags.add(tag)

    # Fork bomb is a pure text signature; scan the raw command once.
    if _FORK_BOMB_RE.search(parse.raw):
        _add(
            out,
            tag="fork_bomb",
            risk=RiskTier.HARDLINE,
            decision=Decision.FORBIDDEN,
            reason="fork bomb",
            segment=parse.raw,
            index=0 if parse.segments else -1,
        )

    # Parser failure/truncation fallback: run the legacy hardline-only regexes
    # on the unparsed text so a malformed quote or a segment past the parser
    # cap can never turn a catastrophic command into an allow.  This is a
    # fail-safe second layer, not the primary detector.
    if parse.parse_errors or parse.truncated or not parse.segments:
        fallback_text = (
            parse.truncated_tail if parse.truncated and not parse.parse_errors else parse.raw
        )
        if fallback_text:
            for pattern in HARDLINE_PATTERNS:
                if pattern.search(fallback_text):
                    _add(
                        out,
                        tag="hardline_fallback",
                        risk=RiskTier.HARDLINE,
                        decision=Decision.FORBIDDEN,
                        reason=f"Hardline fallback:{pattern.pattern}",
                        segment=fallback_text,
                        index=-1,
                        heuristic_id="hardline_fallback",
                    )
                    break

    # Deduplicate by (tag, segment_index), keeping the most severe risk.
    dedup: dict[tuple[str, int], Finding] = {}
    for f in out:
        key = (f.tag, f.segment_index)
        prev = dedup.get(key)
        if prev is None or RISK_ORDER[f.risk] > RISK_ORDER[prev.risk]:
            dedup[key] = f
    return list(dedup.values())


RISK_ORDER = {RiskTier.NORMAL: 0, RiskTier.CRITICAL: 1, RiskTier.HARDLINE: 2}
