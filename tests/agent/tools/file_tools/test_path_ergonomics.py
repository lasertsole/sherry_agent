"""Path ergonomics for the file tools.

Three shapes used to cost the model an extra tool turn:

- ``read_file`` on a directory refused with "Path is a directory" (the model
  then had to run ``ls``/``find``); it now returns the listing.
- ``search_files`` on a file path refused with "Path is not a directory"; it now
  searches inside that one file.
- ``search_files.context`` above 5 failed schema validation; it is clamped.
"""

from __future__ import annotations

import pytest

from agent.tools.file_tools import read_file as read_file_module
from agent.tools.file_tools import search_files as search_files_module
from agent.tools.file_tools.read_file import build_read_file_tool
from agent.tools.file_tools.search_files import SearchFilesInput, build_search_files_tool
from agent.tools.pub_base import path_utils, read_state
from tests.agent.tools._helpers import loads_json

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SESSION = "s-path-ergonomics"


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(path_utils, "ROOT_DIR", root)
    monkeypatch.setenv("SHERRY_PROJECT_DIR", str(root))
    from runtime import state_register_mem

    monkeypatch.setattr(state_register_mem, "_states", {})
    state_register_mem.clear_session(SESSION)
    read_state.forget_all()
    # Deterministic engine: the Python walk (no rg child process in unit tests).
    monkeypatch.setattr(search_files_module, "resolve_rg", lambda: None)
    yield root
    read_state.forget_all()


def _listing(root):
    return loads_json(build_read_file_tool()._core(str(root), session_id=SESSION))


def _search(root, pattern, **kwargs):
    return loads_json(build_search_files_tool()._core(pattern, session_id=SESSION, **kwargs))


class TestDirectoryRead:
    def test_a_directory_path_returns_its_listing(self, project) -> None:
        (project / "pkg").mkdir()
        (project / "pkg" / "module.py").write_text("x = 1\n", encoding="utf-8")
        (project / "a.txt").write_text("hello\n", encoding="utf-8")

        result = _listing(project)

        assert "error" not in result
        assert result["type"] == "directory"
        assert result["count"] == 2
        assert result["entries"] == ["pkg/", "a.txt"], "directories sort first"
        assert result["truncated"] is False

    def test_a_huge_directory_is_bounded_and_says_so(self, project, monkeypatch) -> None:
        monkeypatch.setattr(read_file_module, "_DIRECTORY_LIST_LIMIT", 2)
        for name in ("a.txt", "b.txt", "c.txt"):
            (project / name).write_text("x", encoding="utf-8")

        result = _listing(project)

        assert result["count"] == 3
        assert result["entries"] == ["a.txt", "b.txt"]
        assert result["truncated"] is True


class TestSingleFileSearch:
    def test_a_file_path_searches_only_that_file(self, project) -> None:
        target = project / "a.txt"
        target.write_text("needle\n", encoding="utf-8")
        (project / "b.txt").write_text("needle\n", encoding="utf-8")

        result = _search(project, "needle", path=str(target))

        # Virtual (root-relative) paths are the tool's display convention.
        assert [match["path"] for match in result["matches"]] == ["/a.txt"]

    def test_a_file_name_search_needs_a_directory(self, project) -> None:
        target = project / "a.txt"
        target.write_text("x", encoding="utf-8")

        result = _search(project, "a", target="files", path=str(target))

        assert "parent directory" in result["error"]


class TestContextClamp:
    def test_the_schema_accepts_more_than_five(self) -> None:
        # The old ``le=5`` made this a validation error; the value is clamped.
        assert SearchFilesInput(pattern="x", context=10).context == 10

    def test_context_above_five_is_clamped_to_five(self, project) -> None:
        target = project / "a.txt"
        target.write_text("\n".join(["needle"] + [f"line{i}" for i in range(10)]), encoding="utf-8")

        result = _search(project, "needle", path=str(target), context=10)

        match = result["matches"][0]
        assert len(match["context_after"]) == 5
