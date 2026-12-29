"""Recognize shell grep invocations in a terminal command (for the grep gate).

The gate is deliberately broader than the old "segment starts with grep" hint:
a grep inside a longer compound command, a pipeline, a subshell, ``xargs`` or
``find -exec`` is still a grep invocation and must be blocked while ripgrep is
available. ``git grep`` and quoted words (``echo "grep x"``) are NOT grep
invocations and stay untouched. ``rg`` is never matched.
"""

from __future__ import annotations

import re

_GREP_HEADS = frozenset({"grep", "egrep", "fgrep"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PREFIX_WORDS = frozenset(
    {
        "command",
        "builtin",
        "exec",
        "nohup",
        "time",
        "!",
        "do",
        "then",
        "else",
        "elif",
        "if",
        "while",
        "until",
        "{",
        "}",
        "env",
    }
)
_SUDO_WORDS = frozenset({"sudo", "doas"})
_SUDO_ARG_FLAGS = frozenset({"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-T"})
_TIMEOUT_WORDS = frozenset({"timeout"})
_WRAPPER_WORDS = frozenset({"nice", "stdbuf", "unbuffer", "ionice", "chrt", "taskset", "watch"})
_SHELL_HEADS = frozenset({"bash", "sh", "zsh", "dash"})


def _split_shell_commands(text: str) -> list[str]:
    """Split a shell command on separators outside quotes.

    Separators: ``&&``, ``||``, ``;``, ``|``, newline, ``&`` (except ``>&`` /
    ``&>`` redirection), parentheses (so ``$(...)`` and subshells are scanned)
    and backticks. Quotes are preserved in the returned raw segments.
    """
    commands: list[str] = []
    buf: list[str] = []
    state = "normal"
    i = 0
    n = len(text)

    def flush() -> None:
        segment = "".join(buf).strip()
        buf.clear()
        if segment:
            commands.append(segment)

    while i < n:
        ch = text[i]
        if state == "single":
            buf.append(ch)
            if ch == "'":
                state = "normal"
            i += 1
            continue
        if state == "double":
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                state = "normal"
            i += 1
            continue
        if ch == "'":
            state = "single"
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            state = "double"
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(text[i + 1])
            i += 2
            continue
        if ch in ";\n|()&`":
            if ch == "&" and ((i > 0 and text[i - 1] == ">") or (i + 1 < n and text[i + 1] == ">")):
                buf.append(ch)
                i += 1
                continue
            if ch in "&|" and i + 1 < n and text[i + 1] == ch:
                flush()
                i += 2
                continue
            flush()
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush()
    return commands


def _split_words(text: str) -> list[str]:
    """Quote-aware word split of one command segment (quotes stripped)."""
    words: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue
        if quote == '"':
            if ch == '"':
                quote = None
            elif ch == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 1
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(text[i + 1])
            i += 1
            i += 1
            continue
        if ch.isspace():
            if buf:
                words.append("".join(buf))
                buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        words.append("".join(buf))
    return words


def _command_head(words: list[str]) -> tuple[int, str]:
    """Index/name of the command word after env assignments and shell prefixes."""
    i = 0
    while i < len(words):
        word = words[i]
        if _ENV_ASSIGN_RE.match(word) or word in _PREFIX_WORDS:
            i += 1
            continue
        if word in _SUDO_WORDS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                flag = words[i]
                i += 1
                if flag in _SUDO_ARG_FLAGS and i < len(words):
                    i += 1
            continue
        if word in _TIMEOUT_WORDS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                flag = words[i]
                i += 1
                if flag in {"-s", "-k"} and i < len(words):
                    i += 1
            if i < len(words):
                i += 1  # duration
            continue
        if word in _WRAPPER_WORDS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
            if word in {"nice", "ionice", "chrt", "taskset"} and i < len(words):
                if not words[i].startswith("-") and words[i].lstrip("+-").isdigit():
                    i += 1
            continue
        if word.startswith("-") and i > 0:
            i += 1
            continue
        return i, word.rsplit("/", 1)[-1]
    return len(words), ""


def _is_search_head(head: str, *, include_rg: bool) -> bool:
    return head in _GREP_HEADS or (include_rg and head == "rg")


def _words_invoke_search(words: list[str], *, include_rg: bool, start: int = 0) -> bool:
    """Whether a word list invokes grep (or rg when included) as a command."""
    idx, head = _command_head(words[start:])
    idx += start
    if _is_search_head(head, include_rg=include_rg):
        return True
    if head == "xargs":
        return any(
            _is_search_head(word.rsplit("/", 1)[-1], include_rg=include_rg)
            for word in words[idx + 1 :]
            if not word.startswith("-")
        )
    if head == "find":
        for j, word in enumerate(words[idx + 1 :], start=idx + 1):
            if (
                word in {"-exec", "-execdir", "-ok", "-okdir"}
                and j + 1 < len(words)
                and _is_search_head(words[j + 1].rsplit("/", 1)[-1], include_rg=include_rg)
            ):
                return True
        return False
    if head in _SHELL_HEADS:
        for j, word in enumerate(words[idx + 1 :], start=idx + 1):
            if word.startswith("-") and "c" in word[1:] and j + 1 < len(words):
                return bool(grep_search_segments(words[j + 1], include_rg=include_rg))
    return False


def grep_search_segments(command: str, *, include_rg: bool = False) -> list[str]:
    """Return shell segments in *command* that invoke grep (or rg when included).

    Handles long/compound commands (``cd repo && grep ...``), pipelines
    (``pytest -q | grep FAILED``), ``$(...)``/subshells, ``xargs grep``,
    ``find -exec grep`` and ``bash -c 'grep ...'``. Quoted words and
    ``git grep`` are ignored. The raw segment text is returned for messaging.
    """
    hits: list[str] = []
    for raw in _split_shell_commands(str(command or "")):
        words = _split_words(raw)
        if not words:
            continue
        if _words_invoke_search(words, include_rg=include_rg):
            hits.append(raw.strip())
    return hits


__all__ = ["grep_search_segments"]
