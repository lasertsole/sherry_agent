"""Read file tool with pagination support (offset + limit) and line numbers.

The window is bounded by BOTH a token budget (``read_file_token_budget``, 4000,
CJK-aware: CJK ~2 chars/token, ASCII ~4) and the caller's line ``limit`` — the
stricter wins. The budget is what makes the same response cost the same context
in every language: 2000 lines of English are ~20 000 tokens while 2000 lines of
Chinese are ~50 000. The truncation point is always a line boundary, and a
single line that alone blows the budget is clipped inside itself with a marker —
WHEREVER it sits in the page, so one minified line can never ride the response
whole. ``offset`` counts LINES, so read_file cannot page inside a clipped line:
the hint names the tools that can (search_files / terminal / python_repl).

Two guards keep an oversized file off the heap: a WHOLE-READ REFUSAL (a file
at or above ``read_file_max_whole_read_bytes`` is refused when the caller did
not ask for a range — offset=1 plus the default limit), and a STREAMING path
(at or above ``read_file_fast_path_threshold_bytes`` the reader scans fixed-size
chunks and retains only the window). A range read of a huge file is never
refused. Binary extensions and blocking device paths are rejected in the input
schema, before any fd is opened.

Read-before-write contract: a COMPLETE read (the first page, nothing truncated)
licenses ``write_file`` to overwrite exactly this revision of the file — see
``agent/tools/pub_base/read_state.py``. The revision is taken from the open
descriptor's ``fstat``, so it describes the bytes actually read; a partial read
licenses nothing, and a file that changes afterwards makes the license stale,
which is what refuses the overwrite. A re-read of a file this session already
read IN FULL (the license exists) and whose bytes are unchanged (SHA-256, so a
touch or a same-length rewrite is judged by content) answers with a pointer
instead of the content — read a range (offset >= 2) to force content.
"""

import base64
import hashlib
import json
import os
import time
from pathlib import Path

from loguru import logger
from typing import Any, override
from pydantic import BaseModel, Field, field_validator
from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from agent.tools.pub_base import SessionId
from agent.tools.pub_base import (
    tool_error,
    resolve_tool_session_id,
    _open_no_follow,
    decode_text,
    display_path,
    file_read_lock,
    licensed,
    note_read,
    resolve_tool_path,
    revision_id,
    safe_error_detail,
    sniff_text_encoding,
)
from agent.tools.pub_base.stream_read import read_line_window
from agent.tools.file_tools.line_selector import (
    LineSelector,
    conflict_blocks,
    parse_line_selector,
)
from config.features import MEDIA_PIPELINE, TOKEN_ESTIMATION, TOOLS_TIMEOUTS
from config.path import TEMP_DIR
from pub.func.cjk import is_cjk_codepoint
from pub.func.media.image_compress import ImageTooLargeError, prepare_for_model
from pub.func.message.token_truncation import _chars_for_tokens
from langchain_core.callbacks import CallbackManagerForToolRun


#: Line-count window: the registry is the single source of truth (the schema
#: and the pager both used to hardcode 500/2000).
_READ_DEFAULT_LIMIT = TOOLS_TIMEOUTS["file_tools_read_default_limit"]
_READ_MAX_LIMIT = TOOLS_TIMEOUTS["file_tools_read_max_limit"]

#: Entries shown for a directory read; the listing says when it was cut.
_DIRECTORY_LIST_LIMIT = 200

#: Token budget for one response, and how much of it a page may spend. The
#: ratios mirror ``token_truncation`` (CJK ≈ 2 chars/token, ASCII ≈ 4), so the
#: same budget costs the same context in every language; a budget of 0 (or
#: less) restores the pure line-count window.
_TOKEN_BUDGET = TOOLS_TIMEOUTS["read_file_token_budget"]
_BUDGET_RATIO = TOOLS_TIMEOUTS["read_file_budget_ratio"]
#: HARD per-line ceiling: a line costing more than this is clipped wherever it
#: sits, whatever the page budget says — even with the budget switched off. One
#: minified line can therefore never ride the response whole.
_LINE_TOKEN_CAP = TOOLS_TIMEOUTS["read_file_max_line_tokens"]
_CHARS_PER_TOKEN = TOKEN_ESTIMATION["chars_per_token"]
_CHARS_PER_TOKEN_CJK = TOKEN_ESTIMATION["chars_per_token_cjk"]

#: Whole-file read refusal (0 = off) and the fast/streaming boundary (0 = off).
_MAX_WHOLE_READ = TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]
_FAST_PATH_THRESHOLD = TOOLS_TIMEOUTS["read_file_fast_path_threshold_bytes"]
_STREAM_CHUNK = TOOLS_TIMEOUTS["read_file_stream_chunk_bytes"]

#: Binary extensions refused at the SCHEMA level (no fd, no stat, no read),
#: aligned with ZCode's UNSUPPORTED_BINARY_EXTENSIONS plus the database/lock
#: files this project ships (SQLite stores, swap files).
_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".7z",
        ".a",
        ".bin",
        ".bz2",
        ".class",
        ".dll",
        ".dmg",
        ".dylib",
        ".exe",
        ".gz",
        ".jar",
        ".o",
        ".pyc",
        ".rar",
        ".so",
        ".tar",
        ".tgz",
        ".wasm",
        ".zip",
        # sherry additions: large binaries/databases a project commonly has
        ".db",
        ".sqlite",
        ".sqlite3",
        ".lock",
        ".swp",
        ".swo",
    }
)

#: Image extensions get the native-vision branch (never the text reader).
IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}
)

#: Device paths whose read would block or never end (ZCode's list).
_BLOCKING_DEVICE_PATHS: frozenset[str] = frozenset(
    {
        "/dev/console",
        "/dev/fd/0",
        "/dev/fd/1",
        "/dev/fd/2",
        "/dev/full",
        "/dev/random",
        "/dev/stderr",
        "/dev/stdin",
        "/dev/stdout",
        "/dev/tty",
        "/dev/urandom",
        "/dev/zero",
    }
)

#: Marker put inside a single line that alone blows the whole budget (a
#: minified bundle): the head of that line comes back clipped, so the response
#: stays bounded instead of carrying one 500 MB "line" whole. Applies to every
#: line of the page, not only the first.
_LINE_CLIP_MARKER = "...[{omitted} chars clipped]..."

#: Answer for a re-read of a file this session already read in full and that
#: has not changed: the content is in the conversation, so the pointer is the
#: honest response. Read a RANGE (offset ≥ 2) to force content back.
_UNCHANGED_STUB = (
    "[File unchanged since your last read — its content is already in this "
    "conversation. Do not re-read the whole file; read a specific range with "
    "offset/limit if you need to re-check part of it.]"
)


def _line_token_cost(line: str, *, cap: float | None = None) -> float:
    """One line's token cost, CJK-aware (the same ratios ``token_truncation`` uses).

    With ``cap`` set, returns as soon as the total EXCEEDS it: the caller only
    needs "is this line over the cap", not the exact cost, so a 500 MB
    newline-free line short-circuits after ~13 600 characters instead of walking
    500 million. A line at or under the cap is walked whole (the exact value is
    accumulated into the page's spent budget), so the no-cap behaviour and every
    under-cap line stay byte-identical.
    """
    total = 0.0
    for char in line:
        total += (
            1.0 / _CHARS_PER_TOKEN_CJK if is_cjk_codepoint(ord(char)) else 1.0 / _CHARS_PER_TOKEN
        )
        if cap is not None and total > cap:
            return total
    return total


def _page_budget_limits() -> tuple[float, float]:
    """The page's token target and its per-line ceiling (``inf`` = unlimited)."""
    target_tokens = _TOKEN_BUDGET * _BUDGET_RATIO if _TOKEN_BUDGET > 0 else float("inf")
    per_line_cap = (
        min(target_tokens, float(_LINE_TOKEN_CAP)) if _LINE_TOKEN_CAP > 0 else target_tokens
    )
    return target_tokens, per_line_cap


def _file_extension(lower_path: str) -> str | None:
    """The dot-extension of an already-lowercased path (``None`` when absent)."""
    last_sep = max(lower_path.rfind("/"), lower_path.rfind("\\"))
    basename = lower_path[last_sep + 1 :]
    dot = basename.rfind(".")
    if dot <= 0:
        return None
    return basename[dot:]


def _unchanged_since_last_read(
    session_id: str,
    resolved: Path,
    offset: int,
    read_stat: os.stat_result,
    content_sha256: str,
) -> bool:
    """True when this session already holds exactly these bytes in context.

    Only a from-the-start read can be stubbed (``offset == 1``) and only off a
    license — and a license exists only for a COMPLETE prior read, so a
    truncated or ranged first read never stubs. The revision comes from the
    descriptor whose bytes were just read. The SHA-256 of those bytes is the
    authority: a ``touch`` must not hide a changed file, and an equal
    ``mtime:size`` must not hide changed CONTENT. The hash is already computed
    from the bytes this call read, so comparing it is not an extra disk pass;
    ``mtime:size`` only serves as the fallback for legacy licenses that have
    no hash stored.
    """
    if offset != 1 or not session_id:
        return False
    license_entry = licensed(session_id, resolved)
    if license_entry is None or license_entry.source != "read":
        # No license, or a license this session got by WRITING the file: the
        # content is not something it read (and a caller asking to read a file
        # it just wrote gets the content, not a pointer).
        return False
    if license_entry.content_sha256:
        # A real hash beats `mtime:size`: a same-length rewrite can keep both
        # the mtime and the size while changing every byte.
        return bool(content_sha256) and license_entry.content_sha256 == content_sha256
    # Legacy license (or one earned by an in-place edit): no hash to compare,
    # so the old revision check is all the evidence we have.
    return license_entry.revision == revision_id(read_stat)


class ReadFileInput(BaseModel):
    """Input schema for paginated read_file."""

    file_path: str = Field(description="Path to the file to read (absolute, relative, or ~/path)")
    offset: int = Field(
        default=1,
        ge=1,
        description="Line number to start reading from (1-indexed, default: 1)",
    )
    limit: int = Field(
        default=_READ_DEFAULT_LIMIT,
        ge=1,
        le=_READ_MAX_LIMIT,
        description=(
            f"Maximum number of lines to read "
            f"(default: {_READ_DEFAULT_LIMIT}, max: {_READ_MAX_LIMIT}); "
            f"the response is also capped at ~{_TOKEN_BUDGET} tokens"
        ),
    )
    session_id: SessionId = ""

    @field_validator("file_path")
    @classmethod
    def _reject_binary_and_device_paths(cls, path: str) -> str:
        """Refuse binary extensions / blocking device paths BEFORE any syscall.

        ``sniff_text_encoding`` can only tell after the bytes are read; by then
        a large ``.zip`` is already on the heap. These two lists are ZCode's
        schema-level gate, plus this project's database/lock files.

        A FIELD validator on purpose (not a model-level one): the agent's tool
        node filters validation errors by their ``loc`` to keep only arguments
        the model controls, and a model-level error (``loc=()``) is dropped —
        the model would get a blank "fix the error" message instead of this
        refusal.

        A trailing GJC selector (``archive.zip:10-20``) is stripped first, or
        the extension check would see ``.zip:10-20`` and miss the refusal.
        """
        stripped, _selector, _error = parse_line_selector(path)
        lower = (stripped if _selector is not None else path).lower()

        if lower in _BLOCKING_DEVICE_PATHS:
            raise ValueError(
                f"Cannot read '{path}': this device file would block or produce infinite output."
            )

        extension = _file_extension(lower)
        if extension in _BINARY_EXTENSIONS:
            raise ValueError(
                f"This tool cannot read binary files. The file appears to be "
                f"a binary {extension} file. Use terminal (file/xxd/strings) "
                f"to inspect it."
            )
        return path


def _add_line_numbers(content: str, start_line: int = 1) -> str:
    """Add line numbers in ``LINE_NUM|CONTENT`` format (compact, no padding)."""
    lines = content.split("\n")
    numbered = []
    for i, line in enumerate(lines, start=start_line):
        numbered.append(f"{i}|{line}")
    return "\n".join(numbered)


class ReadFileTool(BaseTool):
    """Read a file with pagination and line numbers.

    Returns JSON with:
      - content:      line-numbered text (``LINE_NUM|CONTENT`` format)
      - total_lines:  total lines in the file
      - file_size:    file size in bytes
      - truncated:    whether the response was truncated
      - hint:         (optional) pagination hint when truncated
    """

    name: str = "read_file"
    args_schema: ArgsSchema | None = ReadFileInput
    description: str = (
        "Read a file with pagination and line numbers. "
        "Use offset and limit to read specific sections of large files: a "
        "whole-file read of a file over the whole-read limit is refused with "
        "the file size, so pass offset/limit to page it. Binary files and "
        "device paths are refused. "
        "A GJC line selector on the path reads a section directly: "
        "'src/app.py:50-200' reads lines 50-200, ':50-200,960-973' several "
        "ranges, ':42' one line, ':conflicts' the git conflict hunks, ':raw' "
        "the file without line numbers. A selector overrides offset/limit. "
        "Reading the WHOLE file (first page, nothing truncated) is what allows "
        "write_file to overwrite it later — write_file refuses to replace a file "
        "this session has not read. Image files (png/jpg/gif/webp/bmp/tiff) are "
        "shown to a vision model directly; a model without image input gets the "
        "path for the image_to_text skill instead."
    )
    metadata: dict[str, Any] | None = {
        "scope": "both",
        "concurrent_safe": True,
        "compactable": True,
        "prune_summary": "file content",
        "delegation_pressure": "count",
        "idempotent": True,
    }

    # ── shared core ────────────────────────────────────────────────────────

    def _read_bytes(self, resolved: Path) -> tuple[bytes | None, os.stat_result | None, str | None]:
        """Read every byte through a no-follow descriptor.

        The descriptor also yields the revision of exactly the bytes about to
        be read: a writer replacing the path mid-read cannot license content
        this call never saw.
        """
        try:
            fd = _open_no_follow(resolved, os.O_RDONLY)
            try:
                read_stat = os.fstat(fd)
                with os.fdopen(fd, "rb") as f:
                    fd = -1
                    data = f.read()
            finally:
                if fd >= 0:
                    os.close(fd)
        except Exception as e:
            logger.debug("read_file: read failed", exc_info=True)
            return None, None, tool_error(f"Failed to read file: {safe_error_detail(e)}")
        return data, read_stat, None

    def _read_pdf(
        self,
        resolved: Path,
        root: Path,
        raw: bytes,
        session_id: str,
        offset: int,
        limit: int,
    ) -> str | list[dict[str, Any]]:
        """Native PDF block, or rendered page images for image-only models."""
        from agent.middlewares.llm_capability_cache import get_capability
        from agent.middlewares.media_pipeline.tool_media import effective_model_key

        label = display_path(resolved, root)
        max_bytes = TOOLS_TIMEOUTS["pdf_max_file_bytes"]
        if len(raw) > max_bytes:
            return json.dumps(
                {"error": "pdf_too_large", "max_bytes": max_bytes, "size": len(raw)},
                ensure_ascii=False,
            )

        model_key = effective_model_key(session_id)
        provider, _, model = model_key.partition("/")
        pdf_cap = get_capability(provider, model, "pdf") if model else "auto"
        vision_cap = get_capability(provider, model, "vision") if model else "auto"
        page_range_requested = offset > 1 or limit != _READ_DEFAULT_LIMIT
        max_pages = int(TOOLS_TIMEOUTS["pdf_max_pages_per_request"])
        text = f"[PDF read: {label} ({len(raw)} bytes)]"

        if pdf_cap == "supported" and not page_range_requested:
            encoded = base64.b64encode(raw).decode("ascii")
            if provider == "anthropic":
                block = {
                    "type": "document",
                    "source": {
                        "type": "base64",
                        "media_type": "application/pdf",
                        "data": encoded,
                    },
                }
            else:
                block = {
                    "type": "file",
                    "file": {
                        "filename": resolved.name,
                        "file_data": f"data:application/pdf;base64,{encoded}",
                    },
                }
            return [{"type": "text", "text": text}, block]

        if pdf_cap == "supported" and page_range_requested and vision_cap != "supported":
            return json.dumps({"error": "pdf_pages_images_unsupported"}, ensure_ascii=False)

        if vision_cap != "supported":
            return json.dumps({"error": "pdf_not_supported"}, ensure_ascii=False)

        from agent.tools.pub_base.pdf_render import PdfRenderUnavailable, render_pdf_pages

        first_page = offset
        page_count = min(max(1, limit), max_pages)
        try:
            pages = render_pdf_pages(
                resolved,
                first_page=first_page,
                last_page=first_page + page_count - 1,
                dpi=int(TOOLS_TIMEOUTS["pdf_render_dpi"]),
                timeout_s=float(TOOLS_TIMEOUTS["pdf_render_timeout_s"]),
            )
        except PdfRenderUnavailable as exc:
            return json.dumps(
                {"error": "pdf_render_unavailable", "message": str(exc)},
                ensure_ascii=False,
            )

        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        for page in pages[:max_pages]:
            try:
                prepared = prepare_for_model(
                    page.data,
                    max_dimension=int(MEDIA_PIPELINE["image_compress_max_dimension"]),
                    max_tokens=int(MEDIA_PIPELINE["image_compress_max_tokens"]),
                    token_ratio=float(MEDIA_PIPELINE["image_compress_token_ratio"]),
                )
            except ImageTooLargeError:
                continue
            encoded = base64.b64encode(prepared.data).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{prepared.media_type};base64,{encoded}"},
                }
            )
        if len(content) == 1:
            return json.dumps({"error": "pdf_render_failed"}, ensure_ascii=False)
        return content

    def _read_image(
        self, resolved: Path, root: Path, raw: bytes, session_id: str
    ) -> str | list[dict[str, Any]]:
        """Return a native ``image_url`` ToolMessage payload (or the skill hint).

        The compressed copy is written once so the existing
        ``native_image_content`` path (the browser-screenshot mechanism) can
        attach it; the text keeps the ORIGINAL path for the ``image_to_text``
        fallback.
        """
        from agent.middlewares.media_pipeline.tool_media import native_image_content

        label = display_path(resolved, root)
        max_bytes = TOOLS_TIMEOUTS["read_image_max_bytes"]
        if len(raw) > max_bytes:
            return json.dumps(
                {
                    "error": "read_image_input_too_large",
                    "max_bytes": max_bytes,
                    "size": len(raw),
                },
                ensure_ascii=False,
            )
        try:
            prepared = prepare_for_model(
                raw,
                max_dimension=int(MEDIA_PIPELINE["image_compress_max_dimension"]),
                max_tokens=int(MEDIA_PIPELINE["image_compress_max_tokens"]),
                token_ratio=float(MEDIA_PIPELINE["image_compress_token_ratio"]),
            )
        except ImageTooLargeError as exc:
            return json.dumps(
                {"error": "read_image_input_too_large", "message": str(exc)},
                ensure_ascii=False,
            )
        except Exception as exc:  # noqa: BLE001 — not a decodable image
            return json.dumps(
                {
                    "error": "read_image_failed",
                    "message": safe_error_detail(exc),
                },
                ensure_ascii=False,
            )

        directory = Path(TEMP_DIR) / "read_images"
        directory.mkdir(parents=True, exist_ok=True)
        # Content-addressed name: reading the same image again reuses the temp
        # copy instead of growing the directory.
        digest = hashlib.sha256(prepared.data).hexdigest()[:16]
        saved = directory / f"{digest}{prepared.extension}"
        if not saved.exists():
            try:
                saved.write_bytes(prepared.data)
            except OSError as exc:
                return json.dumps(
                    {"error": "read_image_failed", "message": safe_error_detail(exc)},
                    ensure_ascii=False,
                )

        text = f"[Image read: {label} ({len(raw)} bytes, {prepared.width}x{prepared.height})]"
        content = native_image_content(session_id, text, saved)
        if isinstance(content, str):
            content += (
                f"\nThe current model does not accept image input; use the "
                f"image_to_text skill on {label}."
            )
        return content

    def _directory_listing(self, directory: Path, root: Path) -> str:
        """Return a bounded listing for a directory path.

        Directories sort first, then files, both case-insensitively; each
        directory name keeps a trailing ``/`` the model can recognize. The cap
        keeps one huge checkout from flooding the context — ``truncated`` says
        the rest exists.
        """
        try:
            entries = sorted(
                directory.iterdir(), key=lambda entry: (not entry.is_dir(), entry.name.lower())
            )
        except OSError as exc:
            return json.dumps(
                {"error": f"Cannot list directory: {safe_error_detail(exc)}"}, ensure_ascii=False
            )
        names = [
            f"{entry.name}/" if entry.is_dir() else entry.name
            for entry in entries[:_DIRECTORY_LIST_LIMIT]
        ]
        return json.dumps(
            {
                "path": display_path(directory, root),
                "type": "directory",
                "entries": names,
                "count": len(entries),
                "truncated": len(entries) > _DIRECTORY_LIST_LIMIT,
            },
            ensure_ascii=False,
        )

    def _core(
        self,
        file_path: str,
        offset: int = 1,
        limit: int = _READ_DEFAULT_LIMIT,
        session_id: str = "",
    ) -> str | list[dict[str, Any]]:
        path_part, selector, selector_error = parse_line_selector(file_path)
        if selector_error:
            return json.dumps({"error": selector_error}, ensure_ascii=False)
        root, resolved, error = resolve_tool_path(path_part, session_id, "read file", mode="read")
        if error is not None or resolved is None or root is None:
            return error or tool_error("Could not resolve the path")
        root = root

        if not resolved.exists():
            return json.dumps(
                {"error": f"File not found: {display_path(resolved, root)}"}, ensure_ascii=False
            )
        if resolved.is_dir():
            # A directory read answers with its listing instead of a bare error:
            # the model asked for the path and a "Path is a directory" refusal
            # only costs another tool turn (``ls`` / ``find``).
            return self._directory_listing(resolved, root)

        suffix = resolved.suffix.lower()
        if suffix == ".pdf" or suffix in IMAGE_EXTENSIONS:
            # Reject an oversized media file BEFORE reading it whole: the cap
            # is a memory guard as much as a provider guard.
            try:
                media_size = resolved.stat().st_size
            except OSError:
                media_size = 0
            if suffix == ".pdf":
                max_media_bytes = TOOLS_TIMEOUTS["pdf_max_file_bytes"]
                if media_size > max_media_bytes:
                    return json.dumps(
                        {
                            "error": "pdf_too_large",
                            "max_bytes": max_media_bytes,
                            "size": media_size,
                        },
                        ensure_ascii=False,
                    )
            else:
                max_media_bytes = TOOLS_TIMEOUTS["read_image_max_bytes"]
                if media_size > max_media_bytes:
                    return json.dumps(
                        {
                            "error": "read_image_input_too_large",
                            "max_bytes": max_media_bytes,
                            "size": media_size,
                        },
                        ensure_ascii=False,
                    )
            raw, _stat, read_error = self._read_bytes(resolved)
            if read_error is not None or raw is None:
                return read_error or tool_error("Failed to read the media file")
            if suffix == ".pdf":
                return self._read_pdf(resolved, root, raw, session_id, offset, limit)
            return self._read_image(resolved, root, raw, session_id)

        try:
            file_size = resolved.stat().st_size
        except OSError:
            file_size = 0

        # The selective views (multi-range, :conflicts) need their own reader:
        # they join discontiguous windows and never license a write. A single
        # range and :raw translate into the ordinary offset/limit machinery
        # below and keep every behaviour it already has.
        if selector is not None and (selector.kind == "conflicts" or selector.is_selective):
            return self._read_selected(resolved, root, file_size, selector, session_id)
        if selector is not None and selector.ranges:
            start, end = selector.ranges[0]
            offset, limit = start, end - start + 1
        elif selector is not None and selector.kind == "raw":
            # A bare :raw reads the whole file without line numbers; it pages
            # like an explicit range so a huge file is still bounded.
            offset, limit = 1, _READ_MAX_LIMIT

        # Whole-read refusal: the caller did not ask for a RANGE (first page at
        # the default limit) and the file is over the limit. A range read of the
        # same file is never refused — refusing it would leave a model that
        # wants to page a big file with no way in. Nothing is opened or read.
        whole_read_attempt = offset == 1 and limit == _READ_DEFAULT_LIMIT
        if _MAX_WHOLE_READ > 0 and whole_read_attempt and file_size >= _MAX_WHOLE_READ:
            return json.dumps(
                {
                    "error": (
                        f"File is {file_size} bytes ({file_size / 1024:.1f} KiB), "
                        f"exceeding the {_MAX_WHOLE_READ} byte whole-read limit. "
                        f"Use offset and limit to read it in sections."
                    ),
                    "path": display_path(resolved, root),
                    "file_size": file_size,
                    "hint": (
                        "This file is too large to read whole. "
                        f"Use an explicit range, e.g. offset=1&limit={_READ_MAX_LIMIT} "
                        f"to read the first {_READ_MAX_LIMIT} lines, or use "
                        "search_files to find specific content."
                    ),
                },
                ensure_ascii=False,
            )

        # Streaming path: the file is read chunk by chunk, so only the window
        # (plus one clipped line head) ever reaches the heap.
        numbered = selector.wants_line_numbers if selector is not None else True
        if _FAST_PATH_THRESHOLD > 0 and file_size >= _FAST_PATH_THRESHOLD:
            return self._paginate_streaming(
                resolved, root, file_size, offset, limit, session_id, numbered=numbered
            )

        # A same-path writer must not change the bytes between the read and the
        # revision/license below. Different paths take independent gates.
        with file_read_lock(resolved):
            data, read_stat, error = self._read_bytes(resolved)
            if error is not None or data is None or read_stat is None:
                return error or tool_error("Failed to read file")

            return self._paginate(
                resolved,
                root,
                data,
                read_stat,
                file_size,
                offset,
                limit,
                session_id,
                numbered=numbered,
            )

    def _read_selected(
        self,
        resolved: Path,
        root: Path,
        file_size: int,
        selector: LineSelector,
        session_id: str,
    ) -> str:
        """The discontiguous views: several ranges or the git conflict hunks.

        The whole file is read once (bounded by the same streaming threshold a
        whole read has) and the requested windows are cut out of it. The result
        is a SELECTIVE view by construction: it never licenses a write and is
        never stubbed as unchanged, whatever it covers.
        """
        del session_id  # the read state is deliberately not advanced
        if _FAST_PATH_THRESHOLD > 0 and file_size >= _FAST_PATH_THRESHOLD:
            return json.dumps(
                {
                    "error": (
                        f"File is {file_size} bytes — too large for a "
                        f"':{selector.kind or 'ranges'}' read (limit {_FAST_PATH_THRESHOLD}). "
                        "Use single ranges (offset/limit, they stream) or search_files."
                    ),
                    "path": display_path(resolved, root),
                    "file_size": file_size,
                },
                ensure_ascii=False,
            )

        with file_read_lock(resolved):
            data, read_stat, error = self._read_bytes(resolved)
        if error is not None or data is None or read_stat is None:
            return error or tool_error("Failed to read file")
        encoding = sniff_text_encoding(data)
        if encoding is None:
            return json.dumps(
                {
                    "error": (
                        "File is binary or not UTF-8/UTF-16 text "
                        f"({file_size} bytes); read_file shows text only."
                    ),
                    "path": display_path(resolved, root),
                },
                ensure_ascii=False,
            )
        all_lines = decode_text(data, encoding).splitlines(keepends=True)
        total_lines = len(all_lines)

        blocks = conflict_blocks(all_lines) if selector.kind == "conflicts" else selector.ranges
        if not blocks:
            return json.dumps(
                {
                    "content": "",
                    "total_lines": total_lines,
                    "file_size": file_size,
                    "truncated": False,
                    "truncated_by_token_cap": False,
                    "note": "no conflict markers found in this file",
                },
                ensure_ascii=False,
            )

        requested = sum(end - start + 1 for start, end in blocks)
        if requested > 2 * _READ_MAX_LIMIT:
            return json.dumps(
                {
                    "error": (
                        f"Selector asks for {requested} lines; a selective read is "
                        f"capped at {2 * _READ_MAX_LIMIT}. Split it into calls or page "
                        "with offset/limit."
                    ),
                    "path": display_path(resolved, root),
                },
                ensure_ascii=False,
            )

        pieces: list[str] = []
        clamped = False
        _, per_line_cap = _page_budget_limits()
        for start, end in blocks:
            if start > total_lines:
                clamped = True
                continue
            stop = min(end, total_lines)
            if stop < end:
                clamped = True
            chunk: list[str] = []
            for index in range(start - 1, stop):
                line = all_lines[index]
                cost = _line_token_cost(line, cap=per_line_cap)
                if cost > per_line_cap:
                    keep = _chars_for_tokens(line, per_line_cap)
                    line = line[:keep] + _LINE_CLIP_MARKER.format(
                        omitted=len(all_lines[index]) - keep
                    )
                chunk.append(line)
            text = "".join(chunk)
            if text.endswith("\n"):
                text = text[:-1]
            pieces.append(_add_line_numbers(text, start) if selector.wants_line_numbers else text)

        content = "\n...\n".join(pieces)
        result: dict[str, object] = {
            "content": content,
            "total_lines": total_lines,
            "file_size": file_size,
            "truncated": clamped,
            "truncated_by_token_cap": False,
            "selected": True,
        }
        if clamped:
            result["hint"] = (
                "One or more requested ranges ran past the end of the file and "
                f"were clamped (the file has {total_lines} lines)."
            )
        return json.dumps(result, ensure_ascii=False)

    def _paginate_streaming(
        self,
        resolved: Path,
        root: Path,
        file_size: int,
        offset: int,
        limit: int,
        session_id: str,
        *,
        numbered: bool = True,
    ) -> str:
        """Read a window of an oversized file without loading it into memory.

        The exact ``total_lines`` requires reading to EOF (a ``seek``-based
        remainder would be approximate if the file changes), but peak memory is
        one chunk plus the window. A single line longer than the per-line
        ceiling keeps only its head; the rest is counted and dropped.

        This path deliberately returns ``truncated=True`` and NEVER licenses a
        write: a file this large is not something ``write_file`` should replace
        off one paged read.
        """
        limit = max(1, min(limit, _READ_MAX_LIMIT))
        page_offset = offset
        _, per_line_cap = _page_budget_limits()
        max_line_chars = (
            int(per_line_cap * _CHARS_PER_TOKEN) if per_line_cap not in (0, float("inf")) else None
        )

        try:
            with file_read_lock(resolved):
                fd = _open_no_follow(resolved, os.O_RDONLY)
                try:
                    page_lines, total_lines, encoding, is_binary, clipped_lines = read_line_window(
                        fd,
                        page_offset,
                        limit,
                        encoding=None,
                        chunk_bytes=_STREAM_CHUNK,
                        max_line_chars=max_line_chars,
                        clip_marker=_LINE_CLIP_MARKER,
                    )
                finally:
                    os.close(fd)
        except Exception as e:  # noqa: BLE001 - surface a read failure as a tool error
            logger.debug("read_file: streaming read failed", exc_info=True)
            return tool_error(f"Failed to read file: {safe_error_detail(e)}")

        if is_binary or encoding is None:
            return json.dumps(
                {
                    "error": (
                        "File is binary or not UTF-8/UTF-16 text "
                        f"({file_size} bytes); read_file shows text only."
                    ),
                    "path": display_path(resolved, root),
                    "hint": (
                        "Use terminal (file/xxd/strings, or python) to inspect resource "
                        "files; write_file and patch_file do not edit them."
                    ),
                },
                ensure_ascii=False,
            )

        offset = max(1, min(page_offset, total_lines + 1))
        pre_clipped = frozenset(
            line_no - page_offset + 1
            for line_no in clipped_lines
            if page_offset <= line_no < page_offset + len(page_lines)
        )
        page_lines, spent_tokens, clipped = self._window(
            page_lines, 1, limit, pre_clipped=pre_clipped
        )

        end_line = offset + len(page_lines) - 1
        page_text = "".join(page_lines)
        if page_text.endswith("\n"):
            page_text = page_text[:-1]
        numbered_content = (
            _add_line_numbers(page_text, offset) if page_text and numbered else page_text
        )

        target_tokens, _ = _page_budget_limits()
        result: dict[str, object] = {
            "content": numbered_content,
            "total_lines": total_lines,
            "file_size": file_size,
            "truncated": True,
            "truncated_by_token_cap": bool(_TOKEN_BUDGET > 0 and spent_tokens >= target_tokens),
            "oversized": True,
        }
        shown_end = min(end_line, total_lines)
        hint = (
            f"Use offset={end_line + 1} to continue reading "
            f"(showing {offset}-{shown_end} of {total_lines} lines"
        )
        if clipped:
            hint += (
                "; one line alone exceeded the whole budget and was clipped"
                " — read_file cannot page INSIDE a line, so for that line's"
                " remainder use search_files (regex with context), or terminal"
                " (head -c / tail -c / dd) / python_repl (slicing)"
            )
        if _TOKEN_BUDGET > 0:
            hint += f", ~{int(spent_tokens)} tokens of the {_TOKEN_BUDGET} budget"
        result["hint"] = hint + ")"
        return json.dumps(result, ensure_ascii=False)

    def _paginate(
        self,
        resolved: Path,
        root: Path,
        data: bytes,
        read_stat: os.stat_result,
        file_size: int,
        offset: int,
        limit: int,
        session_id: str,
        *,
        numbered: bool = True,
    ) -> str:
        """Decode a window of the file and license a whole-file read.

        A binary (or non-UTF-8/UTF-16) file is refused with its size and never
        licensed, so write_file cannot replace it with text.
        """
        encoding = sniff_text_encoding(data)
        if encoding is None:
            return json.dumps(
                {
                    "error": (
                        "File is binary or not UTF-8/UTF-16 text "
                        f"({file_size} bytes); read_file shows text only."
                    ),
                    "path": display_path(resolved, root),
                    "hint": (
                        "Use terminal (file/xxd/strings, or python) to inspect resource "
                        "files; write_file and patch_file do not edit them."
                    ),
                },
                ensure_ascii=False,
            )
        raw = decode_text(data, encoding)

        all_lines = raw.splitlines(keepends=True)
        total_lines = len(all_lines)
        offset = max(1, min(offset, total_lines + 1))
        limit = max(1, min(limit, _READ_MAX_LIMIT))

        # Hash the bytes actually read (not a re-encode of ``raw``): the
        # comparison in `_unchanged_since_last_read` must describe the same
        # content regardless of the file's codec (UTF-8 vs UTF-16 BOM).
        content_sha256 = hashlib.sha256(data).hexdigest()
        if _unchanged_since_last_read(session_id, resolved, offset, read_stat, content_sha256):
            return json.dumps(
                {
                    "content": _UNCHANGED_STUB,
                    "total_lines": total_lines,
                    "file_size": file_size,
                    "truncated": False,
                    "truncated_by_token_cap": False,
                    "unchanged": True,
                },
                ensure_ascii=False,
            )

        page_lines, spent_tokens, clipped = self._window(all_lines, offset, limit)

        end_line = offset + len(page_lines) - 1
        page_text = "".join(page_lines)

        if page_text.endswith("\n"):
            page_text = page_text[:-1]

        numbered_content = (
            _add_line_numbers(page_text, offset) if page_text and numbered else page_text
        )
        # A clipped single line is truncation too: the caller has NOT seen the
        # whole file, so no write license may be granted off this read.
        truncated = total_lines > end_line or clipped

        if offset == 1 and not truncated:
            # The whole file is in this response: license an overwrite of this
            # revision (a partial read licenses nothing). The codec rides along,
            # so a later write keeps the file's own encoding.
            note_read(
                session_id,
                resolved,
                revision_id(read_stat),
                encoding=encoding,
                content_sha256=content_sha256,
                read_at=time.time(),
            )

        target_tokens, _ = _page_budget_limits()
        result: dict[str, object] = {
            "content": numbered_content,
            "total_lines": total_lines,
            "file_size": file_size,
            "truncated": truncated,
            # Why the page stopped: the token budget (true) or the line
            # window/end of file (false). The caller can page on with a larger
            # offset in both cases; the flag tells it whether shrinking the
            # range would help.
            "truncated_by_token_cap": bool(_TOKEN_BUDGET > 0 and spent_tokens >= target_tokens),
        }
        if truncated:
            shown_end = min(end_line, total_lines)
            hint = (
                f"Use offset={end_line + 1} to continue reading "
                f"(showing {offset}-{shown_end} of {total_lines} lines"
            )
            if clipped:
                # The one case read_file cannot page through itself: `offset`
                # counts LINES, so the rest of a clipped line has no read_file
                # address. Name the tools that do reach it.
                hint += (
                    "; one line alone exceeded the whole budget and was clipped"
                    " — read_file cannot page INSIDE a line, so for that line's"
                    " remainder use search_files (regex with context), or terminal"
                    " (head -c / tail -c / dd) / python_repl (slicing)"
                )
            if _TOKEN_BUDGET > 0:
                hint += f", ~{int(spent_tokens)} tokens of the {_TOKEN_BUDGET} budget"
            result["hint"] = hint + ")"

        return json.dumps(result, ensure_ascii=False)

    @staticmethod
    def _window(
        all_lines: list[str],
        offset: int,
        limit: int,
        *,
        pre_clipped: frozenset[int] = frozenset(),
    ) -> tuple[list[str], float, bool]:
        """The lines to return, bounded by BOTH the token budget and *limit*.

        The walk stops at a LINE boundary, so line numbers stay continuous (the
        window may overshoot the budget by the whole line that crossed it — that
        line is itself capped, see below, so the page stays within roughly twice
        the budget).

        PER-LINE HARD CAP: a line that alone blows the page budget is clipped
        inside itself with a marker — wherever it sits in the page, not just
        first. (Clipping only the page's first line left the real hole: a
        minified 500 MB "line" on line 2 rode the response WHOLE and pushed it
        past every bound.) The ceiling is ``read_file_max_line_tokens``, which
        applies even when the page budget is switched off. ``clipped`` reports
        that a clip happened, so the caller knows the file was NOT seen whole
        and no write license may ride this read. With the budget switched off
        (0) this is the line-count window plus that per-line ceiling.

        ``pre_clipped`` names lines (1-based indices into ``all_lines``) the
        streaming reader already clipped to a bounded head — they arrive with
        the marker and their true omitted count, so they are counted at
        ``per_line_cap`` and never clipped a second time.

        :returns: ``(page_lines, spent_tokens, clipped)``.
        """
        target_tokens, per_line_cap = _page_budget_limits()
        page_lines: list[str] = []
        spent = 0.0
        clipped = False
        for index in range(offset - 1, len(all_lines)):
            if len(page_lines) >= limit:
                break
            line = all_lines[index]
            if index + 1 in pre_clipped:
                page_lines.append(line)
                spent += per_line_cap
                clipped = True
                break
            cost = _line_token_cost(line, cap=per_line_cap)
            if cost > per_line_cap:
                keep = _chars_for_tokens(line, per_line_cap)
                omitted = len(line) - keep
                page_lines.append(line[:keep] + _LINE_CLIP_MARKER.format(omitted=omitted))
                spent += per_line_cap
                clipped = True
                break
            page_lines.append(line)
            spent += cost
            if spent >= target_tokens:
                break
        return page_lines, spent, clipped

    @override
    def _run(
        self,
        file_path: str,
        offset: int = 1,
        limit: int = _READ_DEFAULT_LIMIT,
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str | list[dict[str, Any]]:
        session_id = resolve_tool_session_id(session_id, run_manager)
        return self._core(file_path, offset, limit, session_id)

    @override
    async def _arun(
        self,
        file_path: str,
        offset: int = 1,
        limit: int = _READ_DEFAULT_LIMIT,
        session_id: str = "",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str | list[dict[str, Any]]:
        session_id = resolve_tool_session_id(session_id, run_manager)
        return self._core(file_path, offset, limit, session_id)


def build_read_file_tool() -> ReadFileTool:
    tool = ReadFileTool()
    tool.handle_tool_error = True
    return tool
