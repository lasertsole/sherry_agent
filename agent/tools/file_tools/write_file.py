"""write file tool with project root restriction and autopep8 formatting for .py files.

Concurrency contract: the main agent and every subagent share one process and
one tool instance, so two writers can target the same file at once. Every write
runs under ``file_write_lock`` (in-process per-path lock, then the cross-process
``flock``) and lands through ``atomic_write_text_no_follow`` — a reader sees the
old content or the new content, never a torn file, and a crash mid-write cannot
truncate the target.

Read-before-write contract: overwriting an existing file additionally requires
that THIS session has read it — a complete ``read_file``, a previous whole-file
write, or a patch/app rendered against a read — tracked in
``agent/tools/pub_base/read_state.py``. The license's revision is passed to the
atomic write as ``expected_revision``, so an edit that landed after the read is
REFUSED ("re-read and retry") instead of silently destroyed; a file this
session never read is refused outright. ``append`` does not overwrite, so it
stays licensed-free."""

import asyncio
import contextlib
import json
import os
import stat
from pathlib import Path
from typing import Any, override

from pydantic import BaseModel, Field, model_validator

from loguru import logger

from langchain_core.callbacks import CallbackManagerForToolRun
from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema

from agent.tools.pub_base import SessionId
from agent.tools.pub_base.shadow_git import ensure_checkpoint
from agent.tools.pub_base import (
    tool_error,
    FileBusyError,
    FileLicense,
    StaleWriteError,
    resolve_tool_session_id,
    _open_no_follow,
    atomic_write_bytes_no_follow,
    decode_text,
    display_path,
    encode_text,
    file_revision,
    file_write_lock,
    licensed,
    note_edit,
    note_overwrite,
    read_bytes_no_follow,
    resolve_tool_path,
    check_writable_dir,
    safe_error_detail,
    sniff_text_encoding,
)
from agent.tools.file_tools.patch_file import _unified_diff
from agent.tools.pub_base.evidence_recorder import invalidates_evidence


class FormattedWriteFileInput(BaseModel):
    """The LLM-facing write schema (three fields) plus the injected session id.

    The three fields reproduce ``langchain_community``'s ``WriteFileInput``
    verbatim — same names, same descriptions, same required set — because the
    model sees this schema. That package is archived, so the shape lives here
    now; ``tests/agent/tools/test_tool_schema_goldens.py`` freezes it.
    """

    file_path: str = Field(description="name of file")
    text: str = Field(description="text to write to file")
    append: bool = Field(default=False, description="Whether to append to an existing file.")

    #: Runtime-injected; excluded from the model-facing schema.
    session_id: SessionId = ""

    @model_validator(mode="before")
    @classmethod
    def _accept_content_alias(cls, values: Any) -> Any:
        """Accept ``content`` as an alias for ``text``.

        Models routinely send ``content`` (the name other file-API surfaces use)
        instead of ``text``; four measured writes failed with a bare
        ``text: Field required`` (2026-11-30). The model-facing JSON schema is
        frozen by ``tests/agent/tools/test_tool_schema_goldens.py`` (it
        reproduces ``langchain_community``'s ``WriteFileInput`` verbatim), so the
        alias is a BEFORE validator rather than a new field: the schema stays
        byte-identical while the call still lands. ``text`` wins when both are
        present.
        """
        if isinstance(values, dict) and values.get("content") is not None:
            if not str(values.get("text") or "").strip():
                values = {**values, "text": values["content"]}
        return values


def _format_py_code(text: str) -> str:
    """Format Python code using autopep8 if the content looks like valid Python."""
    try:
        # optional formatter dependency, installed per host
        import autopep8  # pyright: ignore[reportMissingImports]

        formatted = autopep8.fix_code(text)
        return formatted
    except Exception:
        return text


class UnreadFileError(Exception):
    """An overwrite of a file this session has no read license for."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"File not read in this session: {path}")
        self.path = path


def _overwrite_precondition(session_id: str, resolved: Path) -> FileLicense | None:
    """The license an overwrite is checked and encoded against.

    ``None`` means "no precondition": the write attempt answers with its own
    error. Only REGULAR files are gated — a symlinked final component is refused
    by the write itself (``ELOOP``, the established policy) and a directory
    fails with its own error, so "read it first" would be nonsense for either.
    A path that does not exist is licensed as ``absent`` (and encoded as
    UTF-8), so a create is refused by the atomic write when another writer
    creates the file first — the same gate a stale license hits.
    :raises UnreadFileError: The file exists and this session never read it.
    """
    try:
        info = resolved.lstat()
    except FileNotFoundError:
        return FileLicense(revision="absent")
    except OSError:
        return None  # unreadable metadata: let the write attempt answer
    if not stat.S_ISREG(info.st_mode):
        return None
    license = licensed(session_id, resolved)
    if license is None:
        raise UnreadFileError(resolved)
    return license


def _append_bytes_no_follow(resolved: Path, data: bytes) -> None:
    """Append through ``_open_no_follow`` so a symlink final component is refused."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = _open_no_follow(resolved, flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(data)
    finally:
        if fd >= 0:
            os.close(fd)


def _existing_text_encoding(resolved: Path) -> str | None:
    """Encoding of the existing target: a codec, ``None`` for binary, ``"absent"``.

    ``None`` (binary or not UTF-8/UTF-16) is the caller's refusal signal: the
    text tools never write into a file they cannot read back, because that is
    how a resource file gets replaced with mojibake.
    """
    try:
        data, _stat = read_bytes_no_follow(resolved)
    except FileNotFoundError:
        return "absent"
    return sniff_text_encoding(data)


class FormattedWriteFileTool(BaseTool):
    """Write a file to disk, auto-formatting .py content with autopep8."""

    #: Declared on the class like every other tool (the factory used to assign
    #: it, so constructing the class directly produced a nameless tool).
    name: str = "write_file"
    args_schema: ArgsSchema | None = FormattedWriteFileInput
    description: str = (
        "Write file to disk. Creating a file needs nothing else; overwriting a file "
        "that already exists requires having read it in this session first "
        "(read_file) — otherwise the call is refused. Set append=true to add to an "
        "existing file without overwriting it."
    )

    # ── shared core ────────────────────────────────────────────────────────

    @invalidates_evidence()
    def _core(
        self,
        file_path: str,
        text: str,
        append: bool = False,
        session_id: str = "",
    ) -> str:
        """Write (or append) text and answer a JSON result with a diff preview.

        The success payload is ``{"success", "path", "append", "isNew", "diff"}``
        where ``diff`` is a unified diff of old→new (``None`` for creations,
        binary targets, or an undecodable old file — the preview is
        best-effort and never blocks or invalidates the write). The previous
        plain-text ``File written successfully …`` return became JSON
        (2026-10-24): the model reads JSON fine (``patch_file`` precedent) and
        the client renders the diff inline.
        """
        root, resolved, error = resolve_tool_path(file_path, session_id, "write file", mode="write")
        if error is not None or resolved is None or root is None:
            return error or tool_error("Could not resolve the path")
        # Scope gate: reject writes outside the calling subagent's frozen
        # writable_dirs BEFORE any filesystem access. Raises ToolException,
        # which handle_tool_error=True surfaces as an actionable tool error.
        check_writable_dir(resolved, session_id, "write file")

        # Take one shadow snapshot before the first write of this turn. It is
        # fail-open: a broken shadow store never blocks the write.
        ensure_checkpoint(
            session_id, reason=f"before_write:write_file:{display_path(resolved, root)}"
        )

        # The diff preview's old half: the file as it stands BEFORE the write.
        # Best-effort — an undecodable or unreadable file simply yields no diff.
        existed = resolved.exists()
        old_content = self._read_preview_text(resolved) if existed else None

        try:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            # One writer per path at a time: in-process (other agents) and
            # cross-process (a second Sherry process on the same project root).
            with file_write_lock(resolved):
                error = self._write_locked(resolved, root, text, append, session_id)
        except StaleWriteError:
            return json.dumps(
                {
                    "error": "File changed on disk since it was read.",
                    "path": display_path(resolved, root),
                    "hint": "Re-read the file and retry the write.",
                },
                ensure_ascii=False,
            )
        except FileBusyError as e:
            return json.dumps(
                {
                    "error": str(e),
                    "path": display_path(resolved, root),
                    "hint": "Another process is writing this file; retry shortly.",
                },
                ensure_ascii=False,
            )
        except Exception as e:
            # Same JSON shape as every other branch.
            return tool_error(safe_error_detail(e), path=display_path(resolved, root))

        if error is not None:
            return error

        # The diff preview's new half: what the file holds AFTER the write
        # (re-read rather than reconstructed, so the .py formatter and the
        # UTF-16 re-encodes are reflected without duplicating their logic).
        diff: str | None = None
        if old_content is not None:
            new_content = self._read_preview_text(resolved)
            if new_content is not None:
                diff = _unified_diff(old_content, new_content, display_path(resolved, root))
        # Keep an ALREADY-RUNNING language server on the new bytes (the file is
        # re-read so the .py formatter's own edits are included). Fail-open.
        try:
            from agent.tools.pub_base.lsp_sync import sync_edited_path

            sync_edited_path(str(resolved), session_id)
        except Exception:  # noqa: BLE001 - advisory only
            logger.debug("LSP edit sync skipped", exc_info=True)
        payload: dict[str, object] = {
            "success": True,
            "path": display_path(resolved, root),
            "append": append,
            "isNew": not existed,
            "diff": diff,
        }
        # Cross-agent coordination (opt-in): a peer's claim on this path is a
        # one-line ADVISORY — the write already succeeded and is never refused.
        notice = _claim_notice(session_id, root, resolved)
        if notice:
            payload["claim_notice"] = notice
        return json.dumps(payload, ensure_ascii=False)

    @staticmethod
    def _read_preview_text(resolved: Path) -> str | None:
        """Best-effort decode for the diff preview (never raises).

        Uses the same encoding detection the write path itself accepts, so the
        old/new halves of a diff are decoded consistently. ANY failure — a
        directory, a symlink race, binary bytes — answers None and the caller
        skips the diff; the preview never carries correctness, so it must
        never be the thing that turns a successful write into an error.
        """
        try:
            encoding = _existing_text_encoding(resolved)
            if encoding is None:
                return None
            return decode_text(read_bytes_no_follow(resolved)[0], encoding)
        except Exception:  # noqa: BLE001 - the preview is strictly optional
            return None

    def _write_locked(
        self,
        resolved: Path,
        root: Path,
        text: str,
        append: bool,
        session_id: str,
    ) -> str | None:
        """Apply the write under the path lock; None on success, else error JSON.

        Three modes: append to Python (whole-file format + one atomic write),
        plain append (O_APPEND semantics, crash-tolerant by construction), and
        overwrite (read-before-write license + revision CAS).
        """
        is_py = resolved.suffix == ".py"
        existing_encoding = _existing_text_encoding(resolved)
        if existing_encoding is None:
            # A resource file (image, archive, UTF-16/legacy text): the
            # text tools refuse rather than replace it with mojibake.
            return json.dumps(
                {
                    "error": (
                        "Target is a binary or non-UTF-8 file "
                        "(only UTF-8 and BOM-marked UTF-16 text is edited)."
                    ),
                    "path": display_path(resolved, root),
                    "hint": (
                        "Use terminal (e.g. cp / python) for resource files; "
                        "write_file edits text only."
                    ),
                },
                ensure_ascii=False,
            )
        if append and existing_encoding not in ("utf-8", "utf-8-sig"):
            # Appending into UTF-16 would either write UTF-8 bytes into a
            # UTF-16 file or plant a second BOM mid-file. A whole-file
            # read + write is the safe path, and the license allows it.
            return json.dumps(
                {
                    "error": (
                        "Cannot append to a non-UTF-8 text file "
                        f"(detected {existing_encoding}); append is UTF-8 only."
                    ),
                    "path": display_path(resolved, root),
                    "hint": "Read the file and write the whole content instead of appending.",
                },
                ensure_ascii=False,
            )
        if is_py and append:
            # Append then format the WHOLE file: one atomic write of the
            # reformatted result instead of the old append+rewrite pair.
            existing = ""
            with contextlib.suppress(FileNotFoundError):
                existing = decode_text(read_bytes_no_follow(resolved)[0], existing_encoding)
            written = encode_text(_format_py_code(existing + text), existing_encoding)
            atomic_write_bytes_no_follow(resolved, written)
            note_edit(session_id, resolved, file_revision(resolved))
            return None
        if append:
            # Plain append keeps O_APPEND semantics (crash-tolerant by
            # construction); the lock still serializes its writers. The
            # bytes are UTF-8 — a BOM (utf-8-sig) belongs to the file's
            # first bytes only and is never re-emitted here.
            _append_bytes_no_follow(resolved, text.encode("utf-8"))
            note_edit(session_id, resolved, file_revision(resolved))
            return None

        try:
            license = _overwrite_precondition(session_id, resolved)
        except UnreadFileError:
            return json.dumps(
                {
                    "error": (
                        "File exists but has not been read in this session; "
                        "refusing to overwrite content the agent has not seen."
                    ),
                    "path": display_path(resolved, root),
                    "hint": (
                        "Read it with read_file first, then write — or use "
                        "patch_file for a targeted change."
                    ),
                },
                ensure_ascii=False,
            )
        assert license is not None  # the gate above answered otherwise
        payload = _format_py_code(text) if is_py else text
        written = encode_text(payload, license.encoding)
        # ``absent`` is a real precondition: a file another writer
        # creates in the window is refused, not clobbered.
        atomic_write_bytes_no_follow(
            resolved,
            written,
            expected_revision=license.revision,
        )
        if not is_py:
            # Non-Python languages format through an ALREADY-RUNNING language
            # server (autopep8 covers .py above; a server is never started
            # here). The revision note below is taken AFTER the pass, so the
            # write license describes the formatted bytes, not the pre-format
            # ones. Fail-open: no server, a dead pipe or an unsupported method
            # keeps the file exactly as written.
            try:
                from agent.tools.pub_base.lsp_sync import format_edited_file

                format_edited_file(str(resolved), session_id)
            except Exception:  # noqa: BLE001 - advisory formatting
                logger.debug("LSP write-time format skipped", exc_info=True)
        # This session authored the whole file: it knows the revision
        # it produced, so the next overwrite is licensed against it
        # — and in the codec it was written in.
        note_overwrite(
            session_id,
            resolved,
            file_revision(resolved),
            encoding=license.encoding,
        )
        return None

    @override
    def _run(
        self,
        file_path: str,
        text: str,
        append: bool = False,
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str:
        session_id = resolve_tool_session_id(session_id, run_manager)
        return self._core(file_path, text, append, session_id)

    @override
    async def _arun(
        self,
        file_path: str,
        text: str,
        append: bool = False,
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str:
        session_id = resolve_tool_session_id(session_id, run_manager)
        return await asyncio.to_thread(self._core, file_path, text, append, session_id)


def _claim_notice(session_id: str, root: Path, resolved: Path) -> str | None:
    """The advisory claim line for a successful write, or ``None`` (fail-open)."""
    try:
        from agent.tools.coordination_tools import claim_notice_for

        return claim_notice_for(session_id, root, resolved)
    except Exception:  # noqa: BLE001 - advisory only, never a write precondition
        return None


def build_write_file_tool() -> BaseTool:
    tool = FormattedWriteFileTool()
    tool.handle_tool_error = True
    tool.metadata = {
        "scope": "both",
        "concurrent_safe": False,
        "compactable": True,
        "prune_summary": "file write",
        "idempotent": False,
        "side_effect_scope": "workspace",
        "subagent_roles": ["executor"],
    }
    return tool
