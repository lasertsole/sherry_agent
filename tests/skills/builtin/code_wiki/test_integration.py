"""Integration checks for code_wiki export, paths, migration, and lint."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.tools.code_intel import CodeIndexer  # noqa: E402
from config.features.agent_side import CODE_INTEL  # noqa: E402
from skills.builtin.code_wiki.scripts import core  # noqa: E402
from skills.builtin.llm_wiki.scripts import search  # noqa: E402

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def exported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    repo = tmp_path / "repo"
    files = {
        "pkg/base.py": "class Base:\n    pass\n\nclass Marker:\n    pass\n",
        "pkg/child.py": (
            "from pkg.base import Base, Marker\n\n"
            "def helper():\n    return 1\n\n"
            "class Child(Base, Marker):\n"
            "    def run(self):\n        return helper()\n"
        ),
        "chain/a.py": "def a():\n    return 1\n",
        "chain/b.py": "from chain.a import a\n\ndef b():\n    return a()\n",
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    db = tmp_path / "codeintel" / "index.db"
    result = CodeIndexer(str(db), CODE_INTEL).index_directory(repo)
    assert result.errors == []
    wiki_root = tmp_path / "wikis" / "code-wiki"
    monkeypatch.setattr(core, "get_wiki_path", lambda _tenant=None: wiki_root)
    export_result = core.export_wiki_from_index("demo", str(db))
    assert export_result["fallback"] is False
    return wiki_root / "demo", export_result


def test_export_writes_frontmatter_index_log_schema_and_markdown_links(
    exported: tuple[Path, dict],
) -> None:
    output, result = exported
    readme = (output / "README.md").read_text(encoding="utf-8")
    architecture = (output / "architecture.md").read_text(encoding="utf-8")
    module_text = "\n".join(
        p.read_text(encoding="utf-8") for p in (output / "modules").glob("*.md")
    )
    index_text = (output / "index.md").read_text(encoding="utf-8")
    log_text = (output / "log.md").read_text(encoding="utf-8")
    state = json.loads((output / ".codewiki-state.json").read_text(encoding="utf-8"))

    assert readme.startswith("---\n")
    assert "type: overview" in readme
    assert architecture.startswith("---\n")
    assert "type: architecture" in architecture
    assert "type: module" in module_text
    assert "Related:" in module_text
    assert "[README](README.md)" in index_text
    assert f"[{result['modules'][0]}](" in index_text
    assert "## [" in log_text
    assert (output / "SCHEMA.md").is_file()
    assert "[architecture](architecture.md)" in readme
    assert state["grouping_engine"] == "directory"
    assert state["link_style"] == "markdown"


def test_lint_code_wiki_passes_on_a_fresh_export(
    exported: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    output, _result = exported
    # The code_wiki marker intentionally excludes code-wiki trees from the
    # llm_wiki scan; move it aside here to lint the generated pages themselves.
    (output / ".codewiki-state.json").rename(output.parent / "state.json")
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: output)

    report = search.lint_wiki()

    assert report["errors"] == []
    assert report["frontmatter_issues"] == []
    assert report["orphan_pages"] == []
    assert report["broken_links"] == []
    assert report["stale_pages"] == []
    assert report["tag_audit"] == []
    assert report["index_completeness"]["missing_from_index"] == []


def test_lint_flags_missing_frontmatter_and_broken_links(
    exported: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    output, _result = exported
    (output / ".codewiki-state.json").rename(output.parent / "state.json")
    module_path = next((output / "modules").glob("*.md"))
    original = module_path.read_text(encoding="utf-8")
    without_frontmatter = original.split("---", 2)[2].lstrip("\n")
    module_path.write_text(without_frontmatter + "\nSee [[ghost]].\n", encoding="utf-8")
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: output)

    report = search.lint_wiki()

    assert report["frontmatter_issues"]
    assert any(item["target"] == "ghost" for item in report["broken_links"])


def test_default_path_uses_app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "APP_HOME", tmp_path)
    monkeypatch.setitem(core.SKILLS_TOOLING, "code_wiki_home", "")
    monkeypatch.delenv("SHERRY_CODE_WIKI_DIR", raising=False)

    assert core.get_wiki_path() == tmp_path / "wikis" / "code-wiki"


def test_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    override = tmp_path / "custom-code-wiki"
    monkeypatch.setenv("SHERRY_CODE_WIKI_DIR", str(override))
    monkeypatch.setitem(core.SKILLS_TOOLING, "code_wiki_home", "")

    assert core.get_wiki_path() == override.resolve()


def test_migrate_legacy_code_wiki_moves_a_state_marked_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "project_root", tmp_path)
    monkeypatch.setattr(core, "APP_HOME", tmp_path / "home")
    monkeypatch.setitem(core.SKILLS_TOOLING, "code_wiki_home", "")
    legacy = tmp_path / "src" / "data" / "wiki" / "demo"
    legacy.mkdir(parents=True)
    (legacy / ".codewiki-state.json").write_text("{}", encoding="utf-8")
    legacy_other = tmp_path / "src" / "data" / "code-wiki" / "keep"
    legacy_other.mkdir(parents=True)
    (legacy_other / "notes.txt").write_text("not marked", encoding="utf-8")

    moved = core.migrate_legacy_code_wiki()

    target = tmp_path / "home" / "wikis" / "code-wiki" / "demo"
    assert (target / ".codewiki-state.json").is_file()
    assert str(target) in moved["moved"]
    assert (tmp_path / "src" / "data" / "code-wiki" / "keep").is_dir()
    again = core.migrate_legacy_code_wiki()
    assert again["moved"] == []
