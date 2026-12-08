"""Tests for the incremental type-check file selector.

The graph is injected as a small duck-typed stand-in so these tests verify the
closure logic (transitivity, cap, edge cases) without rescanning the whole repo.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import cast

import pytest
from grimp import ImportGraph

from scripts.checks import incremental_typecheck as itc

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


class _FakeGraph:
    """ImportGraph stand-in: `direct` maps a module to the modules importing it.

    Mirrors grimp's `find_downstream_modules`, which is transitive ("even
    indirectly"), so the transitivity assertion below tests the caller logic,
    not a fake shortcut.
    """

    def __init__(self, direct: dict[str, set[str]]) -> None:
        self._direct = direct
        self.modules = set(direct) | {dep for targets in direct.values() for dep in targets}
        self.last_as_package: bool | None = None

    def find_downstream_modules(self, module: str, as_package: bool = False) -> set[str]:
        """Return all transitive importers of `module`."""
        self.last_as_package = as_package
        seen: set[str] = set()
        frontier = set(self._direct.get(module, ()))
        while frontier:
            seen |= frontier
            frontier = {
                dep
                for current in frontier
                for dep in self._direct.get(current, ())
                if dep not in seen
            }
        return seen


def _touch(repo: Path, *relative_paths: str) -> None:
    """Create empty source files at the given repo-relative paths."""
    for relative in relative_paths:
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")


def test_reverse_closure_is_transitive(tmp_path: Path) -> None:
    # a is imported by b, which is imported by c: changing a must check all three.
    _touch(tmp_path, "pkg/a.py", "pkg/b.py", "pkg/c.py", "pkg/unrelated.py")
    graph = _FakeGraph({"pkg.a": {"pkg.b"}, "pkg.b": {"pkg.c"}})

    result = itc.affected_files(["pkg/a.py"], graph=cast("ImportGraph", graph), repo_root=tmp_path)

    assert result.capped is False
    assert result.files == (Path("pkg/a.py"), Path("pkg/b.py"), Path("pkg/c.py"))
    assert not result.warnings


def test_changed_package_init_includes_descendant_importers(tmp_path: Path) -> None:
    # Changing __init__.py changes the package surface: callers importing any
    # descendant via a re-export must be checked (as_package=True).
    _touch(tmp_path, "pkg/__init__.py", "pkg/impl.py", "caller.py")
    graph = _FakeGraph({"pkg": {"caller"}})

    result = itc.affected_files(
        ["pkg/__init__.py"], graph=cast("ImportGraph", graph), repo_root=tmp_path
    )

    assert graph.last_as_package is True
    assert result.files == (Path("caller.py"), Path("pkg/__init__.py"))


def test_large_closure_degrades_to_hint(tmp_path: Path) -> None:
    downstream = {f"pkg/mod{i}.py" for i in range(itc.DEFAULT_CAP + 5)}
    _touch(tmp_path, "pkg/core.py", *downstream)
    module_targets = {f"pkg.mod{i}" for i in range(itc.DEFAULT_CAP + 5)}
    graph = _FakeGraph({"pkg.core": module_targets})

    result = itc.affected_files(
        ["pkg/core.py"], graph=cast("ImportGraph", graph), repo_root=tmp_path, cap=itc.DEFAULT_CAP
    )

    assert result.capped is True
    assert result.files == ()
    assert result.total == itc.DEFAULT_CAP + 6  # 205 downstream + the changed file

    hint = io.StringIO()
    result.report(hint)
    assert "skipping basedpyright locally" in hint.getvalue()
    assert str(itc.DEFAULT_CAP) in hint.getvalue()


def test_empty_input_does_not_build_the_graph(tmp_path: Path) -> None:
    # No pyproject.toml in tmp_path: a graph build would fail. The early return
    # must happen before any graph construction.
    result = itc.affected_files([], graph=None, repo_root=tmp_path)

    assert result.files == ()
    assert result.capped is False
    assert result.total == 0
    assert result.warnings == ()


def test_missing_file_is_skipped_with_warning(tmp_path: Path) -> None:
    result = itc.affected_files(
        ["pkg/missing.py"], graph=cast("ImportGraph", _FakeGraph({})), repo_root=tmp_path
    )

    assert result.files == ()
    assert any("does not exist" in warning for warning in result.warnings)


def test_cli_prints_affected_paths_and_cap_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _touch(tmp_path, "pkg/a.py", "pkg/b.py")
    monkeypatch.setattr(itc, "build_import_graph", lambda _root: _FakeGraph({"pkg.a": {"pkg.b"}}))

    code = itc.main(["pkg/a.py", "--repo-root", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.splitlines() == ["pkg/a.py", "pkg/b.py"]
    assert captured.err == ""
