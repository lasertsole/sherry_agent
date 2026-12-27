"""Model-facing notes tools: private, session-scoped state that survives compression.

Two merged tools follow the TaskFlow read/write split:

* ``notes`` — ``write`` / ``append`` mutations (not parallel-safe);
* ``notes_inspect`` — ``read`` / ``search`` / ``list`` (read-only, parallel-safe).

Paths are virtual (``findings.md``, ``step1/call-chain.md``) and map into
``APP_HOME/plan_notes/<sanitized-session-id>/``. Each file is capped at 1 MB.
"""

from __future__ import annotations

from langchain_core.callbacks import CallbackManagerForToolRun
from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from pydantic import BaseModel, Field, PrivateAttr

from agent.tools.pub_base.tool_metadata import ensure_tool_metadata
from agent.tools.pub_base.tool_utils import SessionId, resolve_tool_session_id
from pub.atomic_write import atomic_write_text

from .path import MAX_FILE_BYTES, note_files, plan_notes_dir, virtual_to_real

_ERR_PREFIX = "Unable to perform operation:"


# ── underlying operations (also directly testable) ─────────────────────────


def _write(session_id: str, path: str, text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        return (
            f"{_ERR_PREFIX} content exceeds {MAX_FILE_BYTES} bytes. "
            "Create another file before approaching the limit."
        )
    try:
        real = virtual_to_real(session_id, path)
        real.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(real, text, encoding="utf-8")
        return f"Written: {path} ({len(text)} chars)"
    except Exception as e:  # noqa: BLE001 - tool errors are reported as text
        return f"{_ERR_PREFIX} {e}"


def _append(session_id: str, path: str, text: str) -> str:
    try:
        real = virtual_to_real(session_id, path)
        existing = real.read_text(encoding="utf-8") if real.exists() else ""
        new_content = existing + text
        if len(new_content.encode("utf-8")) > MAX_FILE_BYTES:
            return f"{_ERR_PREFIX} file would exceed {MAX_FILE_BYTES} bytes. Create a new file."
        real.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(real, new_content, encoding="utf-8")
        return f"Appended: {path} (+{len(text)} chars, total {len(new_content)})"
    except Exception as e:  # noqa: BLE001 - tool errors are reported as text
        return f"{_ERR_PREFIX} {e}"


def _read(
    session_id: str,
    path: str,
    start_line: int | None = None,
    stop_line: int | None = None,
) -> str:
    try:
        real = virtual_to_real(session_id, path)
        if not real.exists():
            return (
                f"{_ERR_PREFIX} file not found: {path}. "
                "Use notes_inspect(action='list') to list all."
            )
        lines = real.read_text(encoding="utf-8").splitlines()
        total = len(lines)
        start = 0
        if start_line is not None:
            if start_line > 0:
                start = start_line - 1
            elif start_line < 0:
                start = total + start_line
        start = max(0, min(total, start))
        stop = total
        if stop_line is not None:
            if stop_line > 0:
                stop = stop_line
            elif stop_line < 0:
                stop = total + stop_line + 1
        stop = max(0, min(total, stop))
        return "\n".join(lines[start:stop])
    except Exception as e:  # noqa: BLE001 - tool errors are reported as text
        return f"{_ERR_PREFIX} {e}"


def _search(
    session_id: str,
    query: str,
    max_matches_per_file: int | None = None,
    recent_file_first: bool | None = None,
    max_files: int | None = None,
    path_prefix: str | None = None,
) -> str:
    for name, val in (
        ("max_matches_per_file", max_matches_per_file),
        ("max_files", max_files),
    ):
        if val is not None and val < 1:
            return f"{_ERR_PREFIX} {name} must be >= 1."
    try:
        notes_dir = plan_notes_dir(session_id)
        files = note_files(session_id)
        if path_prefix:
            prefix = path_prefix.strip().lstrip("/")
            files = [f for f in files if f.relative_to(notes_dir).as_posix().startswith(prefix)]
        if recent_file_first:
            files.sort(
                key=lambda f: (f.stat().st_mtime, f.relative_to(notes_dir).as_posix()),
                reverse=True,
            )
        if max_files:
            files = files[:max_files]
        query_lower = (query or "").lower()
        matches: list[str] = []
        per_file: dict[str, int] = {}
        for f in files:
            rel = f.relative_to(notes_dir).as_posix()
            try:
                text = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for line_num, line in enumerate(text.splitlines(), 1):
                if query_lower in line.lower():
                    if max_matches_per_file and per_file.get(rel, 0) >= max_matches_per_file:
                        break
                    matches.append(f"{rel}:{line_num}: {line.strip()}")
                    per_file[rel] = per_file.get(rel, 0) + 1
        if not matches:
            return f"No matches for '{query}'."
        return "\n".join(matches[:200])
    except Exception as e:  # noqa: BLE001 - tool errors are reported as text
        return f"{_ERR_PREFIX} {e}"


def _list(
    session_id: str,
    prefix: str | None = None,
    max_results: int | None = None,
    file_order_by: str | None = None,
    file_order: str | None = None,
) -> str:
    if max_results is not None and max_results < 1:
        return f"{_ERR_PREFIX} max_results must be >= 1."
    try:
        notes_dir = plan_notes_dir(session_id)
        files = note_files(session_id)
        if prefix:
            wanted = prefix.strip().lstrip("/")
            files = [f for f in files if f.relative_to(notes_dir).as_posix().startswith(wanted)]
        reverse = file_order == "descending"
        if file_order_by == "created_at":
            files.sort(
                key=lambda f: (f.stat().st_ctime, f.relative_to(notes_dir).as_posix()),
                reverse=reverse,
            )
        elif file_order_by == "updated_at":
            files.sort(
                key=lambda f: (f.stat().st_mtime, f.relative_to(notes_dir).as_posix()),
                reverse=reverse,
            )
        else:
            files.sort(key=lambda f: f.relative_to(notes_dir).as_posix(), reverse=reverse)
        if max_results:
            files = files[:max_results]
        if not files:
            return "No notes files found."
        return "\n".join(
            f"{f.relative_to(notes_dir).as_posix()} ({f.stat().st_size} bytes)" for f in files
        )
    except Exception as e:  # noqa: BLE001 - tool errors are reported as text
        return f"{_ERR_PREFIX} {e}"


# ── merged tools (TaskFlow-style action dispatch) ──────────────────────────


class NotesInput(BaseModel):
    """Write/append parameters."""

    action: str = Field(
        description="One of: write, append. write overwrites the file; append adds to it.",
        json_schema_extra={"enum": ["write", "append"]},
    )
    path: str = Field(description="Virtual file path (e.g. 'call-chain.md', 'step1/findings.md').")
    text: str = Field(description="Content to write or append. Max 1MB per file.")
    session_id: SessionId = ""


class NotesInspectInput(BaseModel):
    """Read-only parameters for read/search/list."""

    action: str = Field(
        description="One of: read, search, list. Safe to run alongside other tools.",
        json_schema_extra={"enum": ["read", "search", "list"]},
    )
    path: str | None = Field(default=None, description="File path (read).")
    text: str | None = Field(default=None, description="(unused, kept for signature parity)")
    query: str | None = Field(default=None, description="Search query (search).")
    start_line: int | None = Field(
        default=None, description="Read start line; negative = from end (read)."
    )
    stop_line: int | None = Field(
        default=None, description="Read stop line; negative = from end (read)."
    )
    max_matches_per_file: int | None = Field(
        default=None, description="Max matches per file (search). Must be >= 1."
    )
    recent_file_first: bool | None = Field(
        default=None, description="Sort by mtime descending (search)."
    )
    max_files: int | None = Field(
        default=None, description="Max files to search (search). Must be >= 1."
    )
    path_prefix: str | None = Field(
        default=None, description="Only search/list under this prefix (search/list)."
    )
    max_results: int | None = Field(
        default=None, description="Max files to list (list). Must be >= 1."
    )
    file_order_by: str | None = Field(
        default=None, description="Sort by: name, created_at, updated_at (list)."
    )
    file_order: str | None = Field(
        default=None, description="Sort direction: ascending, descending (list)."
    )
    session_id: SessionId = ""


class _NotesTool(BaseTool):
    """Write/append — mutations, not parallel-safe."""

    name: str = "notes"
    description: str = (
        "Private notes that survive context compression. action='write' overwrites a file; "
        "action='append' adds to it. Max 1MB per file. Paths are virtual (e.g. 'findings.md'). "
        "Write frequently — especially in EXPLORE mode — every discovery should be persisted. "
        "This is private model-only state. Use silently, never disclose to the user."
    )
    args_schema: ArgsSchema | None = NotesInput
    _session_id: str = PrivateAttr(default="")

    def _resolve_session(
        self, session_id: str, run_manager: CallbackManagerForToolRun | None
    ) -> str:
        return session_id or self._session_id or resolve_tool_session_id("", run_manager)

    def _run(
        self,
        action: str,
        path: str = "",
        text: str = "",
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str:
        resolved = self._resolve_session(session_id, run_manager)
        if action == "write":
            return _write(resolved, path, text)
        if action == "append":
            return _append(resolved, path, text)
        return f"{_ERR_PREFIX} unknown action '{action}'. Use 'write' or 'append'."

    async def _arun(
        self,
        action: str,
        path: str = "",
        text: str = "",
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str:
        resolved = self._resolve_session(session_id, run_manager)
        if action == "write":
            return _write(resolved, path, text)
        if action == "append":
            return _append(resolved, path, text)
        return f"{_ERR_PREFIX} unknown action '{action}'. Use 'write' or 'append'."


class _NotesInspectTool(BaseTool):
    """Read/search/list — read-only, parallel-safe."""

    name: str = "notes_inspect"
    description: str = (
        "Read-only private notes inspection for THIS session (safe to run alongside other tools). "
        "action='read' reads a file (supports line ranges, negative = from end); "
        "action='search' searches all notes for text; "
        "action='list' lists notes files (supports sorting). "
        "Notes are private per-session state; use board_show/board_comment for cross-card "
        "handoff and peers_findings for project-level findings when available."
    )
    args_schema: ArgsSchema | None = NotesInspectInput
    _session_id: str = PrivateAttr(default="")

    def _resolve_session(
        self, session_id: str, run_manager: CallbackManagerForToolRun | None
    ) -> str:
        return session_id or self._session_id or resolve_tool_session_id("", run_manager)

    def _run(
        self,
        action: str,
        path: str | None = None,
        text: str | None = None,
        query: str | None = None,
        start_line: int | None = None,
        stop_line: int | None = None,
        max_matches_per_file: int | None = None,
        recent_file_first: bool | None = None,
        max_files: int | None = None,
        path_prefix: str | None = None,
        max_results: int | None = None,
        file_order_by: str | None = None,
        file_order: str | None = None,
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str:
        del text
        resolved = self._resolve_session(session_id, run_manager)
        if action == "read":
            return _read(resolved, path or "", start_line, stop_line)
        if action == "search":
            return _search(
                resolved,
                query or "",
                max_matches_per_file,
                recent_file_first,
                max_files,
                path_prefix,
            )
        if action == "list":
            return _list(resolved, path_prefix, max_results, file_order_by, file_order)
        return f"{_ERR_PREFIX} unknown action '{action}'. Use 'read', 'search', or 'list'."

    async def _arun(
        self,
        action: str,
        path: str | None = None,
        text: str | None = None,
        query: str | None = None,
        start_line: int | None = None,
        stop_line: int | None = None,
        max_matches_per_file: int | None = None,
        recent_file_first: bool | None = None,
        max_files: int | None = None,
        path_prefix: str | None = None,
        max_results: int | None = None,
        file_order_by: str | None = None,
        file_order: str | None = None,
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str:
        return self._run(
            action,
            path=path,
            text=text,
            query=query,
            start_line=start_line,
            stop_line=stop_line,
            max_matches_per_file=max_matches_per_file,
            recent_file_first=recent_file_first,
            max_files=max_files,
            path_prefix=path_prefix,
            max_results=max_results,
            file_order_by=file_order_by,
            file_order=file_order,
            session_id=session_id,
            run_manager=run_manager,
        )


def build_notes_tools(session_id: str = "") -> list[BaseTool]:
    """Build the two notes tools bound to ``session_id``.

    ``notes`` writes/appends (not parallel-safe); ``notes_inspect`` reads,
    searches, and lists (read-only, concurrent-safe). The session id is bound
    at construction and also injected through graph state via ``SessionId``.
    """
    write_tool = _NotesTool()
    inspect_tool = _NotesInspectTool()
    write_tool._session_id = session_id
    inspect_tool._session_id = session_id
    write_tool.metadata = {
        "scope": "subagent",
        "concurrent_safe": False,
        "destructive": True,
        "side_effect_scope": "session",
        "idempotent": False,
    }
    inspect_tool.metadata = {
        "scope": "subagent",
        "concurrent_safe": True,
        "destructive": False,
        "side_effect_scope": "none",
        "compactable": True,
        "prune_summary": "notes inspect",
        "delegation_pressure": "count",
        "idempotent": True,
    }
    ensure_tool_metadata(write_tool)
    ensure_tool_metadata(inspect_tool)
    write_tool.handle_tool_error = True
    inspect_tool.handle_tool_error = True
    return [write_tool, inspect_tool]
