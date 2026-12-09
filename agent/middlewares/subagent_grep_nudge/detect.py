"""Recognize grep/rg file-search segments (used by the child grep nudge).

Only counts segments that "text-search files": the segment starts with
grep/egrep/fgrep/rg and is not a piped-in output filter (`cmd | grep`). Any
indeterminate shape (bare &, unclosed quote, `$()` inside a word) returns an
empty list — better to skip a hint than to send a wrong one.
"""

from __future__ import annotations

import re

#: Any call counts as this child having "touched code-intel" (observation/test only; does not change hint cadence).
CODE_INTEL_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "explore",
        "callers",
        "callees",
        "impact",
        "path",
        "semantic_code_search",
        "ast_grep_search",
        "ast_grep_rewrite",
        "lsp_goto_definition",
        "lsp_find_references",
        "lsp_workspace_symbol",
        "lsp_call_hierarchy",
        "lsp_hover",
        "lsp_rename",
        "lsp_diagnostics",
        "lsp_format",
        "lsp_status",
    }
)

_SEARCH_HEADS = frozenset({"grep", "egrep", "fgrep", "rg"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

_NORMAL = "normal"
_SINGLE = "in-single"
_DOUBLE = "in-double"

# Each `_walk` row: (raw segment, preceding separator, that segment's word list).
_Row = tuple[str, str, list[str]]


def _walk(text: str) -> list[_Row] | None:
    """Shared quote-aware scanner: returns None for indeterminate shapes.

    States normal / in-single / in-double; in normal and in-double a backslash
    swallows the next character (kept verbatim, not unescaped). Separators
    && / || / ; / | / newline only take effect in normal; a bare & is merged
    into the word only when adjacent to > (redirection), otherwise the whole
    command is indeterminate.
    """
    rows: list[_Row] = []
    seg: list[str] = []
    word: list[str] = []
    words: list[str] = []
    prev_op = ""
    state = _NORMAL
    i = 0
    size = len(text)

    def finish() -> None:
        """Finish the current segment: collect the word, archive it with the preceding separator, then reset buffers."""
        if word:
            words.append("".join(word))
            word.clear()
        rows.append(("".join(seg), prev_op, list(words)))
        seg.clear()
        words.clear()

    while i < size:
        ch = text[i]

        if state == _SINGLE:
            seg.append(ch)
            word.append(ch)
            if ch == "'":
                state = _NORMAL
            i += 1
            continue

        if state == _DOUBLE:
            seg.append(ch)
            word.append(ch)
            if ch == "\\":
                if i + 1 < size:
                    seg.append(text[i + 1])
                    word.append(text[i + 1])
                    i += 2
                else:
                    i += 1
                continue
            if ch == '"':
                state = _NORMAL
            i += 1
            continue

        # state == _NORMAL
        if ch == "'":
            state = _SINGLE
            seg.append(ch)
            word.append(ch)
            i += 1
            continue
        if ch == '"':
            state = _DOUBLE
            seg.append(ch)
            word.append(ch)
            i += 1
            continue
        if ch == "\\":
            seg.append(ch)
            word.append(ch)
            if i + 1 < size:
                seg.append(text[i + 1])
                word.append(text[i + 1])
                i += 2
            else:
                i += 1
            continue
        if ch == "$" and i + 1 < size and text[i + 1] == "(":
            return None  # $() subshell: words in this segment are indeterminate
        if ch.isspace():
            if word:
                words.append("".join(word))
                word.clear()
            seg.append(ch)
            i += 1
            if ch == "\n":
                finish()
                prev_op = "\n"
            continue
        if ch == "&":
            if i + 1 < size and text[i + 1] == "&":
                finish()
                prev_op = "&&"
                i += 2
                continue
            if (i > 0 and text[i - 1] == ">") or (i + 1 < size and text[i + 1] == ">"):
                seg.append(ch)  # >&1 / &> redirection: merge into the word
                word.append(ch)
                i += 1
                continue
            return None  # bare & (background): indeterminate
        if ch == "|":
            if i + 1 < size and text[i + 1] == "|":
                finish()
                prev_op = "||"
                i += 2
                continue
            finish()
            prev_op = "|"
            i += 1
            continue
        if ch == ";":
            finish()
            prev_op = ";"
            i += 1
            continue
        seg.append(ch)
        word.append(ch)
        i += 1

    if state != _NORMAL:
        return None  # unclosed quote
    finish()
    return rows


def _split_segments(command: str) -> list[tuple[str, str]] | None:
    """Split the command on shell separators into (segment text, preceding separator); None if indeterminate."""
    rows = _walk(command)
    if rows is None:
        return None
    return [(seg, op) for seg, op, _ in rows]


def _scan_words(text: str) -> list[str] | None:
    """Split into words, quote-aware (quotes and backslashes kept verbatim); None if indeterminate."""
    rows = _walk(text)
    if rows is None or len(rows) != 1:
        return None
    return rows[0][2]


def grep_search_segments(command: str, *, include_rg: bool = True) -> list[str]:
    """Return the "text-search files" grep/rg segments in a command (raw text, for hint quoting)."""
    segments = _split_segments(command)
    if segments is None:
        return []
    hits: list[str] = []
    for text, prev_op in segments:
        if prev_op == "|":
            continue  # output filter (cmd | grep), not a code search
        words = _scan_words(text)
        if not words:
            continue
        i = 0
        while i < len(words) and _ENV_ASSIGN_RE.match(words[i]):
            i += 1
        if i >= len(words):
            continue
        head = words[i].strip("'\"")
        heads = _SEARCH_HEADS if include_rg else _SEARCH_HEADS - {"rg"}
        if head in heads:
            hits.append(text.strip())
    return hits
