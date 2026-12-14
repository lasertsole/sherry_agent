"""Quote-aware command decomposition for the command-interception engine.

This is a deliberately bounded parser, not a full shell interpreter:

* POSIX commands are split on unquoted ``&&`` / ``||`` / ``;`` / ``|`` /
  newline, tokenised with quote handling and redirection tokens, and unwrapped
  from ``sudo`` / ``env`` / ``nohup`` / ``command`` / ``exec`` / ``time``.
* ``sh|bash|zsh|dash|fish -c`` and ``cmd /c`` recurse a bounded number of times.
* Suspicious constructs (``$(...)``, backticks, ``eval``, heredocs, ANSI-C
  quoting, ``base64 -d | sh``, PowerShell ``-EncodedCommand``) are flagged.
* Windows gets narrow support: cmd ``&`` splitting on a cmd shell, PowerShell
  ``-Command`` literal recursion and ``-EncodedCommand`` detection.  Dynamic
  construction still escapes static analysis — the OS sandbox stays the boundary.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_WRAPPER_DEPTH = 8
MAX_INNER_DEPTH = 3
MAX_VARIANTS = 32

_SEGMENT_OPS = ("&&", "||")
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "fish", "ksh", "mksh", "busybox"})
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIR_RE = re.compile(r"^(?:\d*|&)(?:>>?|<<?|>\|)$")


@dataclass(frozen=True)
class Segment:
    """One decomposed command segment."""

    argv: tuple[str, ...]
    raw: str
    connector: str = ""
    wrapper_depth: int = 0
    inner_depth: int = 0
    parse_error: bool = False
    suspicious: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParseResult:
    """Result of parsing one command string."""

    raw: str
    segments: tuple[Segment, ...] = ()
    suspicious: tuple[str, ...] = ()
    parse_errors: tuple[str, ...] = ()
    truncated: bool = False
    #: Raw text of segments skipped after the ``MAX_VARIANTS`` cap.
    truncated_tail: str = ""


def _basename(prog: str) -> str:
    name = prog.replace("\\", "/").rsplit("/", 1)[-1]
    return name.lower()


def _split_segments(raw: str, *, split_amp: bool) -> list[tuple[str, str]]:
    """Split on unquoted shell operators; return ``(connector, segment_raw)``."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    connector = ""
    quote: str | None = None
    i = 0
    n = len(raw)

    def flush(op: str) -> None:
        nonlocal connector
        text = "".join(buf).strip()
        if text:
            out.append((connector, text))
        elif op and out:
            # Preserve the operator as connector for the next segment only when
            # the previous segment exists; empty middle pieces are ignored.
            return
        connector = op
        buf.clear()

    while i < n:
        ch = raw[i]
        if quote is not None:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(raw[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(raw[i + 1])
            i += 2
            continue
        two = raw[i : i + 2]
        if two in _SEGMENT_OPS:
            flush(two)
            i += 2
            continue
        if ch in (";", "\n", "|"):
            flush(ch)
            i += 1
            continue
        if split_amp and ch == "&":
            # Do not split redirections like 2>&1 / &>.
            prev = raw[i - 1] if i else ""
            nxt = raw[i + 1] if i + 1 < n else ""
            if prev in "<>" or nxt == ">":
                buf.append(ch)
                i += 1
                continue
            flush("&")
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush("")
    return out


def _tokenize(segment: str, *, posix: bool) -> tuple[tuple[str, ...], bool]:
    """Tokenise one segment, keeping redirections as standalone tokens."""
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    parse_error = False
    i = 0
    n = len(segment)

    def push() -> None:
        if buf:
            tokens.append("".join(buf))
            buf.clear()

    while i < n:
        ch = segment[i]
        if quote is not None:
            if ch == quote:
                quote = None
                i += 1
                continue
            if posix and ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(segment[i + 1])
                i += 2
                continue
            buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if posix and ch == "\\" and i + 1 < n:
            buf.append(segment[i + 1])
            i += 2
            continue
        if ch.isspace():
            push()
            i += 1
            continue
        if ch in ("<", ">"):
            # Keep a preceding fd number or & attached to the redirect token.
            if buf and (buf[-1].isdigit() or buf[-1] == "&") and not tokens:
                # `2>file` at token start; only when buf itself is fd/&.
                pass
            if buf and "".join(buf).isdigit():
                op = "".join(buf)
                buf.clear()
                while i < n and segment[i] in ("<", ">"):
                    op += segment[i]
                    i += 1
                tokens.append(op)
                continue
            push()
            op = ch
            i += 1
            while i < n and segment[i] in ("<", ">"):
                op += segment[i]
                i += 1
            tokens.append(op)
            continue
        buf.append(ch)
        i += 1
    push()
    if quote is not None:
        parse_error = True
    return tuple(tokens), parse_error


def _strip_wrappers(argv: tuple[str, ...]) -> tuple[tuple[str, ...], int]:
    """Remove leading assignments and command wrappers (bounded)."""
    words = list(argv)
    depth = 0
    while depth < MAX_WRAPPER_DEPTH:
        while words and _ASSIGNMENT_RE.match(words[0]):
            words.pop(0)
        if not words:
            break
        prog = _basename(words[0])
        if prog == "sudo":
            j = 1
            while j < len(words):
                w = words[j]
                if w == "--":
                    j += 1
                    break
                if w in ("-u", "-g", "-h", "-p", "-C", "-T", "-U", "-r", "-t"):
                    j += 2
                    continue
                if w.startswith("-"):
                    j += 1
                    continue
                break
            words = words[j:]
        elif prog == "env":
            j = 1
            while j < len(words):
                w = words[j]
                if w == "--":
                    j += 1
                    break
                if w in ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"):
                    j += 2
                    continue
                if w.startswith("-") or _ASSIGNMENT_RE.match(w):
                    j += 1
                    continue
                break
            words = words[j:]
        elif prog in ("nohup",):
            words = words[1:]
        elif prog == "command":
            j = 1
            while j < len(words) and words[j].startswith("-"):
                j += 1
            words = words[j:]
        elif prog == "exec":
            j = 1
            while j < len(words) and words[j].startswith("-"):
                if words[j] == "-a":
                    j += 2
                else:
                    j += 1
            words = words[j:]
        elif prog == "time":
            j = 1
            while j < len(words) and words[j].startswith("-"):
                if words[j] in ("-f", "-o", "--format", "--output"):
                    j += 2
                else:
                    j += 1
            words = words[j:]
        else:
            break
        depth += 1
    return tuple(words), depth


def _scan_suspicious_text(text: str) -> list[str]:
    """Detect shell metacharacter constructs outside single quotes."""
    found: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            if ch == "'" and i + 1 < n and text[i + 1] in ("$", '"', "'", "\\", "`"):
                # ANSI-C quoting $'...' is its own construct; the `$` was seen
                # before we entered the single quote only for $'...' handled below.
                pass
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "$":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == "(":
                if "command_substitution" not in found:
                    found.append("command_substitution")
                i += 2
                continue
            if nxt == "'":
                if "ansi_c_quoting" not in found:
                    found.append("ansi_c_quoting")
                # Skip the single-quoted payload.
                i += 2
                quote = "'"
                continue
        if ch == "`":
            if "backtick" not in found:
                found.append("backtick")
            i += 1
            continue
        if ch == "<" and i + 1 < n and text[i + 1] == "<":
            if "heredoc" not in found:
                found.append("heredoc")
            i += 2
            continue
        i += 1
    return found


def _looks_like_powershell(prog: str) -> bool:
    return prog in ("powershell", "pwsh", "powershell.exe", "pwsh.exe")


def _looks_like_cmd(prog: str) -> bool:
    return prog in ("cmd", "cmd.exe")


def _split_cmd_segments(raw: str) -> list[tuple[str, str]]:
    """Split cmd.exe command lines on unquoted &, &&, ||, |."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    connector = ""
    quote: str | None = None
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == '"':
            quote = ch
            buf.append(ch)
            i += 1
            continue
        two = raw[i : i + 2]
        if two in ("&&", "||"):
            text = "".join(buf).strip()
            if text:
                out.append((connector, text))
            connector = two
            buf.clear()
            i += 2
            continue
        if ch in ("&", "|", ";", "\n"):
            # Skip redirects 2>&1, >file
            prev = raw[i - 1] if i else ""
            nxt = raw[i + 1] if i + 1 < n else ""
            if ch == "&" and (prev in "<>" or nxt == ">"):
                buf.append(ch)
                i += 1
                continue
            text = "".join(buf).strip()
            if text:
                out.append((connector, text))
            connector = ch
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    text = "".join(buf).strip()
    if text:
        out.append((connector, text))
    return out


def _parse_into(
    raw: str,
    *,
    windows: bool,
    split_amp: bool,
    inner_depth: int,
    max_inner: int,
    wrapper_depth: int,
    budget: list[int],
    segments: list[Segment],
    suspicious: list[str],
    errors: list[str],
    truncated: list[bool],
    tail_parts: list[str],
) -> None:
    for text in _scan_suspicious_text(raw):
        if text not in suspicious:
            suspicious.append(text)

    pairs = _split_cmd_segments(raw) if windows else _split_segments(raw, split_amp=split_amp)
    for pos, (connector, seg_raw) in enumerate(pairs):
        if len(segments) >= MAX_VARIANTS:
            truncated[0] = True
            tail_parts.extend(pair_raw for _, pair_raw in pairs[pos:])
            break
        argv, parse_error = _tokenize(seg_raw, posix=not windows)
        if parse_error:
            errors.append(seg_raw)
        words, depth = _strip_wrappers(argv)
        if not words:
            continue
        prog = _basename(words[0])

        # Recursive shell -c / cmd /c / PowerShell -Command unwrapping.
        inner: str | None = None
        inner_windows = windows
        if prog in _SHELLS and inner_depth < max_inner:
            for idx, tok in enumerate(words[1:], start=1):
                if tok == "--":
                    break
                if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                    if idx + 1 < len(words):
                        inner = words[idx + 1]
                    break
                if not tok.startswith("-"):
                    break
        elif _looks_like_cmd(prog) and inner_depth < max_inner:
            for idx, tok in enumerate(words[1:], start=1):
                if tok.lower() in ("/c", "/k"):
                    if idx + 1 < len(words):
                        inner = " ".join(words[idx + 1 :])
                    break
        elif _looks_like_powershell(prog):
            for idx, tok in enumerate(words[1:], start=1):
                low = tok.lower()
                if low in ("-encodedcommand", "-enc", "-encoded", "-e", "-ec"):
                    if "encoded_command" not in suspicious:
                        suspicious.append("encoded_command")
                    inner = None
                    break
                if low in ("-command", "-c"):
                    rest_list = list(words[idx + 1 :])
                    if rest_list:
                        inner = " ".join(rest_list) if len(rest_list) > 1 else rest_list[0]
                    break

        suspicious_here = tuple(_scan_suspicious_text(seg_raw))
        if inner is not None:
            if len(segments) + 1 >= MAX_VARIANTS:
                truncated[0] = True
                tail_parts.append(inner)
                segments.append(
                    Segment(
                        argv=words,
                        raw=seg_raw,
                        connector=connector,
                        wrapper_depth=wrapper_depth + depth,
                        inner_depth=inner_depth,
                    )
                )
            else:
                before = len(segments)
                _parse_into(
                    inner,
                    windows=inner_windows or _looks_like_cmd(prog),
                    split_amp=_looks_like_cmd(prog) or inner_windows,
                    inner_depth=inner_depth + 1,
                    max_inner=max_inner,
                    wrapper_depth=wrapper_depth + depth,
                    budget=budget,
                    segments=segments,
                    suspicious=suspicious,
                    errors=errors,
                    truncated=truncated,
                    tail_parts=tail_parts,
                )
                if len(segments) > before:
                    # Inherit connector onto the first inner segment.
                    first = segments[before]
                    segments[before] = Segment(
                        argv=first.argv,
                        raw=first.raw,
                        connector=connector,
                        wrapper_depth=first.wrapper_depth,
                        inner_depth=first.inner_depth,
                        parse_error=first.parse_error,
                        suspicious=first.suspicious,
                    )
                    # Add the outer shell segment too (harmless, keeps the raw
                    # command auditable for rules/legacy signatures).
                    segments.insert(
                        before,
                        Segment(
                            argv=words,
                            raw=seg_raw,
                            connector=connector,
                            wrapper_depth=wrapper_depth + depth,
                            inner_depth=inner_depth,
                            suspicious=suspicious_here,
                        ),
                    )
                    if len(segments) >= MAX_VARIANTS:
                        truncated[0] = True
                else:
                    segments.append(
                        Segment(
                            argv=words,
                            raw=seg_raw,
                            connector=connector,
                            wrapper_depth=wrapper_depth + depth,
                            inner_depth=inner_depth,
                            parse_error=True,
                            suspicious=suspicious_here,
                        )
                    )
            continue

        segments.append(
            Segment(
                argv=words,
                raw=seg_raw,
                connector=connector,
                wrapper_depth=wrapper_depth + depth,
                inner_depth=inner_depth,
                parse_error=parse_error,
                suspicious=suspicious_here,
            )
        )


def _detect_base64_pipe(segments: list[Segment]) -> list[str]:
    out: list[str] = []
    for prev, cur in zip(segments, segments[1:]):
        if cur.connector not in ("|", "|"):
            continue
        prev_prog = _basename(prev.argv[0]) if prev.argv else ""
        cur_prog = _basename(cur.argv[0]) if cur.argv else ""
        if prev_prog == "base64" and cur_prog in _SHELLS:
            prev_text = " ".join(prev.argv[1:]).lower()
            if any(tok in prev_text for tok in ("-d", "--decode")):
                out.append("base64_pipe_sh")
    return out


def parse_command(raw: str, *, platform: str = "posix", shell: str = "sh") -> ParseResult:
    """Parse *raw* into segments plus suspicious constructs and parse errors."""
    windows = platform == "windows"
    split_amp = shell.lower() in ("cmd", "cmd.exe", "powershell", "pwsh")
    segments: list[Segment] = []
    suspicious: list[str] = []
    errors: list[str] = []
    truncated = [False]
    tail_parts: list[str] = []
    _parse_into(
        raw,
        windows=windows and split_amp,
        split_amp=split_amp,
        inner_depth=0,
        max_inner=MAX_INNER_DEPTH,
        wrapper_depth=0,
        budget=[0],
        segments=segments,
        suspicious=suspicious,
        errors=errors,
        truncated=truncated,
        tail_parts=tail_parts,
    )
    if len(segments) > MAX_VARIANTS:
        tail_parts.extend(seg.raw for seg in segments[MAX_VARIANTS:])
    for extra in _detect_base64_pipe(segments):
        if extra not in suspicious:
            suspicious.append(extra)
    return ParseResult(
        raw=raw,
        segments=tuple(segments[:MAX_VARIANTS]),
        suspicious=tuple(suspicious),
        parse_errors=tuple(errors),
        truncated=truncated[0] or len(segments) > MAX_VARIANTS,
        truncated_tail=" && ".join(tail_parts),
    )
