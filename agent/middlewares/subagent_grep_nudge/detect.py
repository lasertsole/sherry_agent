"""grep/rg 文件搜索段识别（子代理 grep 提示使用）。

只认"对文件做文本搜索"的段：段首是 grep/egrep/fgrep/rg，且不是被管道喂入的
输出过滤段（`cmd | grep`）。任何不可判定的形状（裸 &、未闭合引号、$() 词内
出现）一律返回空列表——宁可不提示，也不误提示。
"""

from __future__ import annotations

import re

#: 任一调用即视为该子代理"已接触 code-intel"（仅用于观测/测试，不改变提示节奏）。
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

# `_walk` 的每行：(段原文, 前置分隔符, 该段词列表)。
_Row = tuple[str, str, list[str]]


def _walk(text: str) -> list[_Row] | None:
    """共用引号感知扫描器：不可判定形状返回 None。

    状态 normal / in-single / in-double；normal 与 in-double 下反斜杠吞掉下一个
    字符（原件保留，不 unescape）。分隔符 && / || / ; / | / 换行仅在 normal 下
    生效；裸 & 仅当紧邻 >（重定向）时并入词，否则整条命令不可判定。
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
        """收尾当前段：先收词，再连同前置分隔符存档，最后重置缓冲。"""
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
            return None  # $() 子 Shell：段内词不可判定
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
                seg.append(ch)  # >&1 / &> 重定向，并入词
                word.append(ch)
                i += 1
                continue
            return None  # 裸 &（后台）：不可判定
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
        return None  # 未闭合引号
    finish()
    return rows


def _split_segments(command: str) -> list[tuple[str, str]] | None:
    """按 Shell 分隔符切段，返回 (段文本, 前置分隔符)；不可判定时返回 None。"""
    rows = _walk(command)
    if rows is None:
        return None
    return [(seg, op) for seg, op, _ in rows]


def _scan_words(text: str) -> list[str] | None:
    """引号感知地切出单词（保留引号与反斜杠原件）；不可判定时返回 None。"""
    rows = _walk(text)
    if rows is None or len(rows) != 1:
        return None
    return rows[0][2]


def grep_search_segments(command: str, *, include_rg: bool = True) -> list[str]:
    """返回命令中"对文件做文本搜索"的 grep/rg 段（原文本，供提示引用）。"""
    segments = _split_segments(command)
    if segments is None:
        return []
    hits: list[str] = []
    for text, prev_op in segments:
        if prev_op == "|":
            continue  # 输出过滤（cmd | grep），不是代码搜索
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
