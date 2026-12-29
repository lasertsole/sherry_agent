"""Tests for code_wiki export options: target, links, chapters, clean and incremental."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.tools.code_intel import CodeIndexer  # noqa: E402
from config.features.agent_side import CODE_INTEL  # noqa: E402
from scripts import sync_wiki  # noqa: E402
from skills.builtin.code_wiki.scripts import core  # noqa: E402

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def indexed_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    files = {
        "pkg/base.py": "class Base:\n    pass\n\ndef helper():\n    return 1\n",
        "pkg/extra.py": "def first():\n    return 1\n\ndef second():\n    return 2\n",
        "chain/node.py": "def chain():\n    return 1\n",
        "chain/extra.py": "def left():\n    return 1\n\ndef right():\n    return 2\n",
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    db = repo / ".codeintel" / "index.db"
    result = CodeIndexer(str(db), CODE_INTEL).index_directory(repo)
    assert result.errors == []
    return repo, db


def test_explicit_output_root_and_repo_target_guard(
    indexed_repo: tuple[Path, Path], tmp_path: Path
) -> None:
    _repo, db = indexed_repo
    target = tmp_path / "wikis" / "custom"

    result = core.export_wiki_from_index("demo", str(db), output_root=target)
    assert result["fallback"] is False
    assert (target / "demo" / "README.md").is_file()

    with pytest.raises(ValueError, match="allow_repo_target"):
        core.export_wiki_from_index("demo", str(db), output_root=tmp_path / "repo")

    allowed = core.export_wiki_from_index(
        "demo", str(db), output_root=tmp_path / "repo", allow_repo_target=True
    )
    assert allowed["fallback"] is False


def test_markdown_and_wikilink_styles(indexed_repo: tuple[Path, Path], tmp_path: Path) -> None:
    _repo, db = indexed_repo
    flat = tmp_path / "flat"
    legacy = tmp_path / "legacy"

    core.export_wiki_from_index("demo", str(db), output_root=flat)
    core.export_wiki_from_index("demo", str(db), output_root=legacy, link_style="wikilink")

    index_flat = (flat / "demo" / "index.md").read_text(encoding="utf-8")
    index_legacy = (legacy / "demo" / "index.md").read_text(encoding="utf-8")
    assert "[README](README.md)" in index_flat
    assert "[[README]]" not in index_flat
    assert "[[README]]" in index_legacy
    state = json.loads((flat / "demo" / ".codewiki-state.json").read_text(encoding="utf-8"))
    assert state["link_style"] == "markdown"

    with pytest.raises(ValueError, match="link_style"):
        core.export_wiki_from_index(
            "demo",
            str(db),
            output_root=tmp_path / "bad",
            link_style="html",  # pyright: ignore[reportArgumentType]
        )


def test_chapter_mode_is_consumed_by_sync_wiki(
    indexed_repo: tuple[Path, Path], tmp_path: Path
) -> None:
    _repo, db = indexed_repo
    target = tmp_path / "chapters"

    result = core.export_wiki_from_index("demo", str(db), output_root=target, chapter_mode=True)
    output = target / "demo"

    for name in result["modules"]:
        assert (output / "modules" / name / "README.md").is_file()
    readme = (output / "README.md").read_text(encoding="utf-8")
    assert f"modules/{result['modules'][0]}/README.md" in readme
    chapters = sync_wiki.discover_chapters(output)
    assert len(chapters) == len(result["modules"]) + 1
    assert {chapter.slug for chapter in chapters} >= {
        f"modules-{name}" for name in result["modules"]
    }


def test_clean_removes_orphan_module_pages(indexed_repo: tuple[Path, Path], tmp_path: Path) -> None:
    _repo, db = indexed_repo
    target = tmp_path / "clean"
    core.export_wiki_from_index("demo", str(db), output_root=target)
    ghost = target / "demo" / "modules" / "ghost.md"
    ghost.write_text("# ghost\n", encoding="utf-8")

    result = core.export_wiki_from_index("demo", str(db), output_root=target, clean=True)

    assert not ghost.exists()
    assert "modules/ghost.md" in result["cleaned"]


def test_hub_ranking_excludes_generic_names(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / ".codeintel").mkdir(parents=True)
    db = source / ".codeintel" / "index.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE symbols (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
            file_path TEXT NOT NULL, line_start INTEGER NOT NULL, language TEXT NOT NULL
        );
        CREATE TABLE call_edges (caller_id INTEGER, callee_id INTEGER);
        INSERT INTO symbols(id, name, kind, file_path, line_start, language) VALUES
            (1, 'get', 'function', 'pkg/api.py', 1, 'python'),
            (2, 'Core', 'class', 'pkg/core.py', 1, 'python'),
            (3, 'a', 'function', 'pkg/a.py', 1, 'python'),
            (4, 'b', 'function', 'pkg/b.py', 1, 'python'),
            (5, 'c', 'function', 'pkg/c.py', 1, 'python');
        INSERT INTO call_edges(caller_id, callee_id) VALUES
            (1, 3), (1, 4), (1, 5), (2, 3), (3, 2);
        """
    )
    conn.commit()
    conn.close()
    target = tmp_path / "hub"

    core.export_wiki_from_index("demo", str(db), output_root=target)

    readme = (target / "demo" / "README.md").read_text(encoding="utf-8")
    hub = readme.split("## Hub Symbols", 1)[1].split("##", 1)[0]
    assert "`get`" not in hub
    assert "`Core`" in hub


def test_class_diagram_ranks_by_degree_and_excludes_noise() -> None:
    by_id = {
        1: {"name": "Top", "kind": "class", "file_path": "pkg/top.py"},
        2: {"name": "Low", "kind": "class", "file_path": "pkg/low.py"},
        3: {"name": "Base", "kind": "class", "file_path": "pkg/base.py"},
        4: {"name": "Base", "kind": "class", "file_path": "web/base.ts"},
        5: {"name": "Config", "kind": "class", "file_path": "config/features/x.py"},
    }
    diagram = core._build_class_diagram(
        [("Top", "Base"), ("Low", "Base"), ("Config", "Base")],
        [],
        {"Top", "Low", "Base", "Config"},
        {1: 12, 2: 1, 3: 4, 4: 2, 5: 20},
        by_id,
        10,
        "2026-01-01",
        "sha",
        False,
        "markdown",
    )

    assert diagram.index("class Top") < diagram.index("class Low")
    assert "pkg_base_py__Base" in diagram
    assert "config_features_x_py__Config" not in diagram


def test_incremental_keeps_unchanged_module_pages(
    indexed_repo: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo, db = indexed_repo
    target = tmp_path / "incremental"
    core.export_wiki_from_index("demo", str(db), output_root=target)
    chain_page = target / "demo" / "modules" / "chain.md"
    chain_page.write_text("<!-- keep me -->\n", encoding="utf-8")
    monkeypatch.setattr(core, "_changed_files_since", lambda _state, _path: {"pkg/base.py"})

    result = core.export_wiki_from_index("demo", str(db), output_root=target, incremental=True)

    assert "pkg" in result["regenerated_modules"]
    assert "chain" in result["skipped_modules"]
    assert "<!-- keep me -->" in chain_page.read_text(encoding="utf-8")


def test_incremental_uses_recorded_source_path(
    indexed_repo: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, db = indexed_repo
    target = tmp_path / "incremental-source-path"
    core.export_wiki_from_index("demo", str(db), output_root=target)
    state_path = target / "demo" / ".codewiki-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["source_path"] = str(repo)
    state["source_sha"] = "known-sha"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    captured: dict[str, str] = {}

    def _fake(state: dict, path: str) -> set[str]:
        captured["path"] = path
        return set()

    monkeypatch.setattr(core, "_changed_files_since", _fake)
    result = core.export_wiki_from_index("demo", str(db), output_root=target, incremental=True)

    assert captured["path"] == str(repo)
    assert result["skipped_modules"] == result["modules"]


def test_incremental_without_previous_state_regenerates_everything(
    indexed_repo: tuple[Path, Path], tmp_path: Path
) -> None:
    _repo, db = indexed_repo
    target = tmp_path / "first"

    result = core.export_wiki_from_index("demo", str(db), output_root=target, incremental=True)

    assert result["skipped_modules"] == []
    assert sorted(result["regenerated_modules"]) == sorted(result["modules"])
