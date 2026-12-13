"""Per-task exploration metric across the main agent and every descendant.

Reliable counting needs the SafeToolNode observer (``evals.shared.tool_ledger``):
the trajectory ledger only projects the MAIN session's stream frames, and the
child chain has no message persistence, so subagent reads/searches are invisible
to every MesMemory- or frame-based counter.

Definitions (documented in ``evals/deepswe/README.md``):
* exploration  — read-only investigation (file reads/search, code-intel reads,
  skill lookups, and shell commands that only inspect);
* verification — tests/lint/type-check commands;
* edit         — file writes/patches and shell commands that mutate files;
* orchestration— todo/taskflow/spawn/question bookkeeping;
* other        — everything else (python_repl experiments, setup, unknown).
Multi-segment shell calls take the highest-priority category
(edit > verification > exploration > other).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from evals.shared.tool_ledger import ToolCallLedger, current

CATEGORIES = ("exploration", "edit", "verification", "orchestration", "other")

EXPLORATION_TOOLS = frozenset(
    {
        "read_file",
        "search_files",
        "ast_grep_search",
        "explore",
        "callers",
        "callees",
        "impact",
        "path",
        "semantic_code_search",
        "lsp_goto_definition",
        "lsp_find_references",
        "lsp_workspace_symbol",
        "lsp_call_hierarchy",
        "lsp_hover",
        "lsp_diagnostics",
        "lsp_status",
        "skill_list",
        "skill_view",
        "message_search",
        "web_search",
        "web_fetch",
        "sessions_messages",
        "sessions_status",
    }
)
EDIT_TOOLS = frozenset(
    {
        "write_file",
        "patch_file",
        "apply_patch",
        "ast_grep_rewrite",
        "lsp_rename",
        "lsp_format",
    }
)
ORCHESTRATION_TOOLS = frozenset(
    {
        "todo",
        "todowrite",
        "todo_write",
        "taskflow",
        "taskflow_inspect",
        "sessions_spawn",
        "sessions_yield",
        "question",
        "compact_now",
    }
)

_EXPLORATION_VERBS = frozenset(
    {
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "ack",
        "find",
        "fd",
        "ls",
        "tree",
        "cat",
        "head",
        "tail",
        "less",
        "more",
        "wc",
        "file",
        "stat",
        "du",
        "diff",
        "pwd",
        "which",
        "type",
        "env",
        "printenv",
        "jq",
    }
)
_EDIT_VERBS = frozenset({"tee", "cp", "mv", "rm", "touch", "patch", "ln", "chmod", "truncate"})
_GIT_EXPLORE = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "blame",
        "grep",
        "ls-files",
        "rev-parse",
        "remote",
        "describe",
        "shortlog",
        "reflog",
        "tag",
    }
)
_GIT_EDIT = frozenset(
    {
        "add",
        "commit",
        "reset",
        "checkout",
        "restore",
        "apply",
        "stash",
        "clean",
        "rm",
        "mv",
        "switch",
    }
)
_TEST_VERBS = frozenset(
    {
        "pytest",
        "py.test",
        "ruff",
        "mypy",
        "pyright",
        "tsc",
        "eslint",
        "jest",
        "vitest",
        "mocha",
        "karma",
        "bandit",
        "coverage",
        "tox",
        "nox",
    }
)
_PRIORITY = {"edit": 0, "verification": 1, "exploration": 2, "other": 3}
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SEGMENT_SPLIT_RE = re.compile(r"&&|\|\||;|\||\n")
_REDIRECT_RE = re.compile(r"(?<![0-9&])>>?\s*([^\s;|&]+)")


def _words(segment: str) -> list[str]:
    return [word for word in segment.strip().split() if word]


def _strip_prefixes(words: list[str]) -> list[str]:
    """Drop env assignments and a ``timeout N`` prefix."""
    index = 0
    while index < len(words) and _ENV_ASSIGN_RE.match(words[index]):
        index += 1
    if index < len(words) and words[index] == "timeout" and index + 1 < len(words):
        index += 2
    return words[index:]


def _has_file_redirect(segment: str) -> bool:
    for match in _REDIRECT_RE.finditer(segment):
        target = match.group(1)
        if target in {"/dev/null", "/dev/stderr", "/dev/stdout"} or target.startswith("&"):
            continue
        return True
    return False


def _is_verification(words: list[str]) -> bool:
    if not words:
        return False
    head = words[0]
    if head in _TEST_VERBS:
        return True
    if head in {"python", "python3"}:
        if "-m" in words:
            module = words[words.index("-m") + 1] if words.index("-m") + 1 < len(words) else ""
            return module in {"pytest", "unittest", "ruff", "mypy", "coverage", "tox", "nox"}
        return False
    if head == "go" and len(words) > 1 and words[1] == "test":
        return True
    if head == "cargo" and len(words) > 1 and words[1] in {"test", "clippy"}:
        return True
    if head in {"npm", "pnpm", "yarn", "bun"}:
        return any(word in {"test", "lint"} for word in words[1:3])
    if head == "make" and len(words) > 1 and words[1] in {"test", "check", "lint"}:
        return True
    if head == "npx" and any(word in _TEST_VERBS for word in words[1:]):
        return True
    return False


def _is_edit(words: list[str], segment: str) -> bool:
    if not words:
        return False
    head = words[0]
    if head in _EDIT_VERBS:
        return True
    if head == "sed" and any(word == "-i" or word.startswith("-i") for word in words[1:]):
        return True
    if head == "awk" and any("inplace" in word for word in words[1:]):
        return True
    if head == "git" and len(words) > 1 and words[1] in _GIT_EDIT:
        return True
    if head == "find" and any(word in {"-delete", "-exec"} for word in words[1:]):
        return True
    return _has_file_redirect(segment)


def _is_exploration(words: list[str]) -> bool:
    if not words:
        return False
    head = words[0]
    if head in _EXPLORATION_VERBS:
        return True
    if head == "sed" or head == "awk":
        return True
    if head == "git" and len(words) > 1 and words[1] in _GIT_EXPLORE:
        return True
    return False


def classify_segment(segment: str) -> str:
    """Classify one shell command segment (no priority folding)."""
    words = _strip_prefixes(_words(segment))
    if _is_edit(words, segment):
        return "edit"
    if _is_verification(words):
        return "verification"
    if _is_exploration(words):
        return "exploration"
    return "other"


def classify_commands(args: dict[str, Any]) -> str:
    """Classify a terminal call: highest-priority category across its segments."""
    raw = args.get("commands") or args.get("command") or ""
    commands = [raw] if isinstance(raw, str) else list(raw or [])
    categories: set[str] = set()
    for command in commands:
        for segment in _SEGMENT_SPLIT_RE.split(str(command)):
            if segment.strip():
                categories.add(classify_segment(segment))
    for category in ("edit", "verification", "exploration"):
        if category in categories:
            return category
    return "other"


def classify_tool(tool_name: str, args: dict[str, Any] | None = None) -> str:
    """Classify one tool call into exploration/edit/verification/orchestration/other."""
    name = str(tool_name or "")
    if name == "terminal":
        return classify_commands(dict(args or {}))
    if name in EXPLORATION_TOOLS:
        return "exploration"
    if name in EDIT_TOOLS:
        return "edit"
    if name in ORCHESTRATION_TOOLS or name.startswith("taskflow"):
        return "orchestration"
    return "other"


def _sort_key(item: dict[str, Any]) -> tuple[int, float]:
    value = item.get("ts")
    if isinstance(value, (int, float)):
        return (0, float(value))
    return (1, 0.0)


def _base_analysis(calls: list[dict[str, Any]]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    by_tool: Counter[str] = Counter()
    terminal: Counter[str] = Counter()
    exploration_before = calls_before = 0
    first_edit: dict[str, Any] | None = None
    ordered = sorted(calls, key=_sort_key)
    for index, call in enumerate(ordered):
        name = str(call.get("tool_name") or "")
        category = classify_tool(name, call.get("args") or {})
        counts[category] += 1
        by_tool[name] += 1
        if name == "terminal":
            terminal[category] += 1
        if first_edit is None:
            if category == "exploration":
                exploration_before += 1
            if category == "edit":
                first_edit = {
                    "tool": name,
                    "ts": call.get("ts"),
                    "call_index": index,
                    "calls_before": calls_before,
                    "exploration_before": exploration_before,
                }
                continue
            calls_before += 1
    total = sum(counts.values())
    non_orchestration = total - counts.get("orchestration", 0)
    return {
        "calls": total,
        "exploration": counts.get("exploration", 0),
        "edit": counts.get("edit", 0),
        "verification": counts.get("verification", 0),
        "orchestration": counts.get("orchestration", 0),
        "other": counts.get("other", 0),
        "exploration_rate": round(counts.get("exploration", 0) / total, 4) if total else 0.0,
        "exploration_share": (
            round(counts.get("exploration", 0) / non_orchestration, 4) if non_orchestration else 0.0
        ),
        "by_tool": dict(by_tool.most_common()),
        "terminal_breakdown": dict(terminal),
        "first_edit": first_edit,
    }


def analyze_calls(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify one agent's calls (pure; exposed for tests)."""
    return _base_analysis(calls)


def _descendants(main_session_id: str) -> list[dict[str, Any]]:
    """Every descendant run's session/role/depth (empty when the registry is gone)."""
    try:
        from agent.tools.subagent.registry.queries import list_descendant_runs
        from agent.tools.subagent.registry.session_keys import denormalize_session_key

        runs = list_descendant_runs(denormalize_session_key(main_session_id))
    except Exception:  # noqa: BLE001 - registry is in-process; never fail the eval
        return []
    out: list[dict[str, Any]] = []
    for run in runs:
        key = str(getattr(run, "child_session_key", "") or "")
        if not key:
            continue
        role = getattr(run, "functional_role", None)
        out.append(
            {
                "session_id": key,
                "depth": int(getattr(run, "depth", 0) or 0),
                "functional_role": str(getattr(role, "value", role or "")),
                "task_name": str(getattr(run, "task_name", "") or ""),
            }
        )
    return out


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "available": False,
        "source": "unavailable",
        "reason": reason,
        "partial": False,
        "main": None,
        "subagents": [],
        "aggregate": None,
    }


def analyze(main_session_id: str, ledger: ToolCallLedger | None = None) -> dict[str, Any]:
    """Main + all descendants from the eval ledger; unavailable when empty."""
    store = ledger or current()
    if store is None:
        return _unavailable("no tool-call ledger installed")
    main_calls = store.snapshot(main_session_id)
    descendants = _descendants(main_session_id)
    if not main_calls and not descendants:
        return _unavailable("no observed tool calls")

    main_analysis = _base_analysis(main_calls)
    subagents: list[dict[str, Any]] = []
    all_calls: list[dict[str, Any]] = list(main_calls)
    for info in descendants:
        calls = store.snapshot(info["session_id"])
        if not calls:
            continue
        analysis = _base_analysis(calls)
        analysis.update(
            {
                "session_id": info["session_id"],
                "depth": info["depth"],
                "functional_role": info["functional_role"],
                "task_name": info["task_name"],
            }
        )
        subagents.append(analysis)
        all_calls.extend(calls)

    aggregate = _base_analysis(all_calls)
    return {
        "available": True,
        "source": "tool_node_ledger",
        "partial": False,
        "main": main_analysis,
        "subagents": subagents,
        "aggregate": aggregate,
        "subagent_calls": sum(item["calls"] for item in subagents),
        "unattributed_calls": len(store.snapshot("")),
    }


async def _trajectory_calls(session_id: str) -> list[dict[str, Any]]:
    """Main-session tool calls from the trajectory ledger (fallback only)."""
    try:
        from server.service.stream.trajectory import (
            get_trajectory_store,
            install_trajectory_hooks,
        )

        install_trajectory_hooks()
        events = await get_trajectory_store().read(session_id, limit=5000)
    except Exception:  # noqa: BLE001 - fallback telemetry, never fatal
        return []
    calls: list[dict[str, Any]] = []
    for event in events:
        if str(event.get("kind") or "") != "tool_start":
            continue
        payload = event.get("payload") or {}
        calls.append(
            {
                "ts": event.get("ts"),
                "tool_name": str(payload.get("tool_name") or ""),
                "args": payload.get("args") or {},
            }
        )
    return calls


async def analyze_task(main_session_id: str) -> dict[str, Any]:
    """Ledger first; fall back to the main trajectory and say so (``partial``)."""
    from evals.shared.tool_ledger import current as active_ledger

    ledger = active_ledger()
    if ledger is not None:
        result = analyze(main_session_id, ledger)
        if result.get("available"):
            return result
    calls = await _trajectory_calls(main_session_id)
    if not calls:
        return _unavailable("no observed tool calls")
    main_analysis = _base_analysis(calls)
    return {
        "available": True,
        "source": "trajectory_main_only",
        "partial": True,
        "main": main_analysis,
        "subagents": [],
        "aggregate": main_analysis,
        "subagent_calls": 0,
        "unattributed_calls": 0,
    }


def summary_line(exploration: dict[str, Any]) -> str:
    """One-line console form of a per-task exploration block."""
    if not exploration.get("available"):
        return f"exploration: unavailable ({exploration.get('reason', '')})"
    aggregate = exploration.get("aggregate") or {}
    main = exploration.get("main") or {}
    return (
        f"exploration: rate={aggregate.get('exploration_rate', 0):.3f} "
        f"main={main.get('exploration_rate', 0):.3f} "
        f"sub_calls={exploration.get('subagent_calls', 0)} "
        f"calls={aggregate.get('calls', 0)}"
    )


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Run-level rollup of the per-task exploration blocks."""
    rows = [result.get("exploration") or {} for result in results]
    available = [row for row in rows if row.get("available")]
    calls = sum(int((row.get("aggregate") or {}).get("calls") or 0) for row in available)
    exploration_calls = sum(
        int((row.get("aggregate") or {}).get("exploration") or 0) for row in available
    )
    return {
        "tasks": len(results),
        "available_tasks": len(available),
        "partial_tasks": sum(1 for row in available if row.get("partial")),
        "total_calls": calls,
        "total_exploration_calls": exploration_calls,
        "mean_exploration_rate": (
            round(
                sum((row.get("aggregate") or {}).get("exploration_rate", 0) for row in available)
                / len(available),
                4,
            )
            if available
            else None
        ),
        "total_subagent_calls": sum(int(row.get("subagent_calls") or 0) for row in available),
        "tasks_with_first_edit": sum(
            1 for row in available if (row.get("aggregate") or {}).get("first_edit")
        ),
        "policy": (
            "exploration = read-only investigation calls / all tool calls; "
            "shell calls are classified by command segments (edit > verification > "
            "exploration > other); main + every descendant run; source=partial means "
            "the SafeToolNode observer was unavailable and only the main trajectory "
            "could be read."
        ),
    }


__all__ = [
    "CATEGORIES",
    "analyze",
    "analyze_calls",
    "classify_commands",
    "classify_segment",
    "classify_tool",
    "summary",
    "summary_line",
]
