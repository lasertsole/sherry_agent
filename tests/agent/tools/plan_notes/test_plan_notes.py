"""Private plan-notes tools: virtual paths, 1 MB cap, actions and ranges."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from langchain_core.tools import BaseTool

from agent.tools.plan_notes.path import (
    MAX_FILE_BYTES,
    note_files,
    plan_notes_dir,
    plan_notes_root,
    remove_plan_notes_dir,
    virtual_to_real,
)
from agent.tools.plan_notes.tool import (
    _append,
    _list,
    _read,
    _search,
    _write,
    build_notes_tools,
)
from agent.tools.pub_base.tool_metadata import REQUIRED_FIELDS

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated_app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from config import path as config_path

    monkeypatch.setattr(config_path, "APP_HOME", tmp_path)


def test_path_mapping_sanitizes_session_and_virtual_paths(tmp_path: Path):
    assert plan_notes_root() == tmp_path / "plan_notes"
    assert plan_notes_dir("agent:main:subagent:ABC") == (
        tmp_path / "plan_notes" / "agent-main-subagent-ABC"
    )
    assert plan_notes_dir("  ").name == "unnamed-session"
    assert plan_notes_dir(".").name == "unnamed-session"
    assert len(plan_notes_dir("x" * 100).name) == 64

    real = virtual_to_real("s1", "/dir/a b/c?.md")
    assert real == plan_notes_dir("s1") / "dir/a-b/c-.md"


@pytest.mark.parametrize("bad", ["..", "../x", "a/../../b", "/../escape"])
def test_virtual_path_blocks_traversal(bad: str):
    with pytest.raises(ValueError, match="path traversal|path is required"):
        virtual_to_real("s1", bad)


def test_write_overwrite_append_and_read_ranges():
    sid = "writer"
    assert _write(sid, "findings.md", "one\ntwo\n") == "Written: findings.md (8 chars)"
    assert _write(sid, "findings.md", "one\ntwo\nthree\nfour\nfive") == (
        "Written: findings.md (23 chars)"
    )
    assert _append(sid, "findings.md", "\nsix") == ("Appended: findings.md (+4 chars, total 27)")

    assert _read(sid, "findings.md") == "one\ntwo\nthree\nfour\nfive\nsix"
    assert _read(sid, "findings.md", start_line=2, stop_line=3) == "two\nthree"
    assert _read(sid, "findings.md", start_line=-2) == "five\nsix"
    assert _read(sid, "findings.md", stop_line=-2) == "one\ntwo\nthree\nfour\nfive"
    assert _read(sid, "findings.md", start_line=3, stop_line=-1) == "three\nfour\nfive\nsix"
    assert _read(sid, "findings.md", start_line=99) == ""
    assert _read(sid, "findings.md", stop_line=0) == "one\ntwo\nthree\nfour\nfive\nsix"


def test_write_creates_parent_directories_and_any_extension():
    sid = "nested"
    assert _write(sid, "step1/call-chain.txt", "A -> B").startswith("Written:")
    assert _write(sid, "step1/overview.md", "hello").startswith("Written:")
    files = [p.relative_to(plan_notes_dir(sid)).as_posix() for p in note_files(sid)]
    assert files == ["step1/call-chain.txt", "step1/overview.md"]


def test_errors_use_unable_prefix_and_do_not_escape(tmp_path: Path):
    out = _write("s1", "", "x")
    assert out.startswith("Unable to perform operation:")
    out = _write("s1", "../outside.md", "x")
    assert out.startswith("Unable to perform operation:")
    assert not (tmp_path / "outside.md").exists()
    assert _read("s1", "missing.md").startswith("Unable to perform operation: file not found")
    assert _append("s1", "a.md", "ok").startswith("Appended:")


def test_one_megabyte_write_and_append_limits():
    sid = "sizes"
    too_big = "x" * (MAX_FILE_BYTES + 1)
    out = _write(sid, "big.md", too_big)
    assert out.startswith("Unable to perform operation: content exceeds")
    assert not (plan_notes_dir(sid) / "big.md").exists()

    assert _write(sid, "exact.md", "y" * MAX_FILE_BYTES).startswith("Written:")
    assert (plan_notes_dir(sid) / "exact.md").stat().st_size == MAX_FILE_BYTES

    assert _write(sid, "grow.md", "a" * (MAX_FILE_BYTES - 1)).startswith("Written:")
    out = _append(sid, "grow.md", "bb")
    assert out.startswith("Unable to perform operation: file would exceed")
    assert (plan_notes_dir(sid) / "grow.md").stat().st_size == MAX_FILE_BYTES - 1
    assert _append(sid, "grow.md", "b").startswith("Appended:")
    assert (plan_notes_dir(sid) / "grow.md").stat().st_size == MAX_FILE_BYTES


def test_unicode_cap_counts_utf8_bytes():
    sid = "unicode"
    # Each CJK char is 3 bytes: 333,334 chars = 1,000,002 bytes.
    out = _write(sid, "cjk.md", "汉" * 333_334)
    assert out.startswith("Unable to perform operation: content exceeds")
    assert _write(sid, "cjk.md", "汉" * 333_333).startswith("Written:")


def test_search_all_files_prefix_limit_and_case_insensitivity(tmp_path: Path):
    sid = "search"
    _write(sid, "alpha.md", "nothing here\n")
    _write(sid, "zeta.txt", "first Needle\nsecond needle\n")
    _write(sid, "sub/beta.md", "third NEEDLE\n")
    old = plan_notes_dir(sid) / "alpha.md"
    middle = plan_notes_dir(sid) / "zeta.txt"
    newest = plan_notes_dir(sid) / "sub/beta.md"
    os.utime(old, (100, 100))
    os.utime(middle, (200, 200))
    os.utime(newest, (300, 300))

    out = _search(sid, "needle")
    assert "zeta.txt:1: first Needle" in out
    assert "zeta.txt:2: second needle" in out
    assert "sub/beta.md:1: third NEEDLE" in out
    assert out.index("sub/beta.md") < out.index("zeta.txt")

    limited = _search(sid, "needle", max_matches_per_file=1)
    assert "zeta.txt:2:" not in limited
    assert "zeta.txt:1:" in limited
    assert "sub/beta.md:1:" in limited

    assert _search(sid, "needle", max_files=1, recent_file_first=True) == (
        "sub/beta.md:1: third NEEDLE"
    )
    assert _search(sid, "needle", path_prefix="sub/") == "sub/beta.md:1: third NEEDLE"
    assert _search(sid, "absent") == "No matches for 'absent'."
    assert _search(sid, "needle", max_matches_per_file=0).startswith(
        "Unable to perform operation: max_matches_per_file must be >= 1"
    )
    assert _search(sid, "needle", max_files=0).startswith(
        "Unable to perform operation: max_files must be >= 1"
    )


def test_list_sorting_prefix_limits_and_empty():
    sid = "listing"
    assert _list(sid) == "No notes files found."
    _write(sid, "b.md", "bbb")
    _write(sid, "a.md", "aa")
    _write(sid, "sub/c.md", "c")
    base = plan_notes_dir(sid)
    os.utime(base / "a.md", (300, 300))
    os.utime(base / "b.md", (100, 100))
    os.utime(base / "sub/c.md", (200, 200))

    assert _list(sid).splitlines() == [
        "a.md (2 bytes)",
        "b.md (3 bytes)",
        "sub/c.md (1 bytes)",
    ]
    assert _list(sid, file_order="descending").splitlines() == [
        "sub/c.md (1 bytes)",
        "b.md (3 bytes)",
        "a.md (2 bytes)",
    ]
    assert _list(sid, file_order_by="updated_at").splitlines()[0].startswith("b.md")
    assert (
        _list(sid, file_order_by="updated_at", file_order="descending")
        .splitlines()[0]
        .startswith("a.md")
    )
    assert _list(sid, prefix="sub/") == "sub/c.md (1 bytes)"
    assert _list(sid, max_results=1) == "a.md (2 bytes)"
    assert _list(sid, max_results=0).startswith(
        "Unable to perform operation: max_results must be >= 1"
    )
    assert _list("missing-session") == "No notes files found."


def test_remove_plan_notes_dir_only_removes_target():
    _write("one", "a.md", "1")
    _write("two", "b.md", "2")
    assert remove_plan_notes_dir("one") is True
    assert not plan_notes_dir("one").exists()
    assert plan_notes_dir("two").is_dir()
    assert remove_plan_notes_dir("one") is False
    assert remove_plan_notes_dir("") is False


def test_built_tools_bind_session_and_expose_metadata():
    tools = build_notes_tools("bound-session")
    assert [t.name for t in tools] == ["notes", "notes_inspect"]
    for tool in tools:
        assert isinstance(tool, BaseTool)
        assert tool.metadata is not None
        assert REQUIRED_FIELDS <= set(tool.metadata)
        assert tool.metadata["scope"] == "subagent"
    notes, inspect = tools
    assert notes.metadata["concurrent_safe"] is False
    assert notes.metadata["destructive"] is True
    assert inspect.metadata["concurrent_safe"] is True
    assert inspect.metadata["destructive"] is False

    assert notes._run(action="write", path="bound.md", text="persisted").startswith("Written:")
    assert inspect._run(action="read", path="bound.md") == "persisted"
    assert inspect._run(action="list") == "bound.md (9 bytes)"
    assert notes._run(action="unknown", path="x", text="y").startswith(
        "Unable to perform operation: unknown action 'unknown'"
    )
    assert inspect._run(action="unknown").startswith(
        "Unable to perform operation: unknown action 'unknown'"
    )
    assert plan_notes_dir("bound-session").is_dir()


@pytest.mark.asyncio
async def test_async_notes_runs_dispatch_identically():
    notes, inspect = build_notes_tools("async-session")
    assert (await notes._arun(action="write", path="a.md", text="async")).startswith("Written:")
    assert (await inspect._arun(action="read", path="a.md")) == "async"
    assert (await notes._arun(action="append", path="a.md", text="!")).startswith("Appended:")
    assert (await inspect._arun(action="search", query="ASYNC")) == "a.md:1: async!"
