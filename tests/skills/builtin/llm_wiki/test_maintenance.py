"""llm_wiki maintenance and lint additions."""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import search  # noqa: E402

pytestmark = [pytest.mark.unit]

maint = search._maint
core = search._core


def _page(path: Path, title: str, page_type: str, body: str, **extra: str) -> None:
    extra_lines = "".join(f"{key}: {value}\n" for key, value in extra.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"title: {title}\n"
        f"created: 2026-01-01\n"
        f"updated: 2026-01-01\n"
        f"type: {page_type}\n"
        "tags: [x]\n"
        f"{extra_lines}"
        "---\n\n"
        f"{body}\n",
        encoding="utf-8",
    )


@pytest.fixture()
def wiki(tmp_path: Path) -> Path:
    root = tmp_path / "wiki"
    _page(root / "entities" / "apple.md", "Apple", "entity", "Apple makes battery.")
    _page(root / "concepts" / "battery.md", "Battery", "concept", "Battery powers apple.")
    return root


def test_default_path_uses_app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "APP_HOME", tmp_path)
    monkeypatch.setitem(core.SKILLS_TOOLING, "llm_wiki_home", "")
    monkeypatch.delenv("SHERRY_WIKI_DIR", raising=False)

    assert core.get_wiki_path() == tmp_path / "wikis" / "llm-wiki"


def test_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    override = tmp_path / "custom-llm-wiki"
    monkeypatch.setenv("SHERRY_WIKI_DIR", str(override))
    monkeypatch.setitem(core.SKILLS_TOOLING, "llm_wiki_home", "")

    assert core.get_wiki_path() == override.resolve()


def test_migrate_legacy_llm_wiki_moves_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "project_root", tmp_path)
    monkeypatch.setattr(core, "APP_HOME", tmp_path / "home")
    monkeypatch.setitem(core.SKILLS_TOOLING, "llm_wiki_home", "")
    legacy = tmp_path / "src" / "data" / "wiki"
    _page(legacy / "entities" / "apple.md", "Apple", "entity", "Apple.")

    moved = core.migrate_legacy_llm_wiki()

    target = tmp_path / "home" / "wikis" / "llm-wiki" / "entities" / "apple.md"
    assert target.is_file()
    assert moved["moved"]
    again = core.migrate_legacy_llm_wiki()
    assert again["moved"] == []


def test_rebuild_index_catalogs_pages(wiki: Path) -> None:
    result = maint.rebuild_index(wiki_root=wiki)

    index_text = (wiki / "index.md").read_text(encoding="utf-8")
    assert result["indexed"] == 2
    assert "[[apple]]" in index_text
    assert "[[battery]]" in index_text
    assert "Apple makes battery." in index_text


def test_rebuild_index_preserves_manual_blocks(wiki: Path) -> None:
    manual = "<!-- manual -->curated note<!-- /manual -->"
    (wiki / "index.md").write_text(f"# Index\n\n{manual}\n", encoding="utf-8")

    maint.rebuild_index(wiki_root=wiki)

    index_text = (wiki / "index.md").read_text(encoding="utf-8")
    assert manual in index_text


def test_check_index_completeness_finds_missing_and_extra(wiki: Path) -> None:
    _page(wiki / "concepts" / "ghost.md", "Ghost", "concept", "Ghost page.")
    (wiki / "index.md").write_text("# Index\n\n- [[apple]]\n- [[phantom]]\n", encoding="utf-8")

    result = maint.check_index_completeness(wiki_root=wiki)

    assert "ghost" in result["missing_from_index"]
    assert "phantom" in result["extra_in_index"]


def test_rotate_log_is_a_noop_under_500(wiki: Path) -> None:
    (wiki / "log.md").write_text("# Log\n\n## [2026-01-01] entry\n", encoding="utf-8")

    result = maint.rotate_log(wiki_root=wiki)

    assert result["rotated"] is False
    assert result["entries"] == 1
    assert (wiki / "log.md").is_file()


def test_rotate_log_archives_over_500_entries(wiki: Path) -> None:
    entries = "".join(f"## [2026-01-01] entry {index}\n" for index in range(501))
    (wiki / "log.md").write_text(entries, encoding="utf-8")

    result = maint.rotate_log(wiki_root=wiki)

    assert result["rotated"] is True
    assert (wiki / "log-2026.md").is_file()
    assert "## [" not in (wiki / "log.md").read_text(encoding="utf-8")


def test_lint_reports_stale_pages(wiki: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _page(
        wiki / "entities" / "old.md",
        "Old",
        "entity",
        "Old page.",
        updated="2000-01-01",
    )
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: wiki)

    report = search.lint_wiki()

    assert "entities/old.md" in report["stale_pages"]


def test_lint_reports_mermaid_unterminated_fence(
    wiki: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (wiki / "entities" / "apple.md").write_text(
        "---\ntitle: Apple\ncreated: 2026-01-01\nupdated: 2026-01-01\ntype: entity\n"
        "tags: [x]\n---\n\nApple.\n\n```mermaid\nflowchart TD\n  A --> B\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: wiki)

    report = search.lint_wiki()
    issues = [
        item
        for item in report["mermaid_issues"]
        if Path(item["file"]).as_posix() == "entities/apple.md"
    ]
    assert issues
    assert issues[0]["issue"] == "unterminated_mermaid_fence"


def test_lint_reports_quality_and_contradiction_signals(
    wiki: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _page(
        wiki / "concepts" / "doubt.md",
        "Doubt",
        "concept",
        "Doubtful claim.",
        confidence="low",
        contradictions="[ghost]",
    )
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: wiki)

    report = search.lint_wiki()

    assert report["quality_signals"]
    assert report["contradictions"]


def test_stale_pages_default_ignores_source_mtime(wiki: Path) -> None:
    _page(
        wiki / "entities" / "sourced.md",
        "Sourced",
        "entity",
        "Sourced page.",
        sources="[raw/articles/source.md]",
        updated=date.today().isoformat(),
    )
    raw = wiki / "raw" / "articles" / "source.md"
    raw.parent.mkdir(parents=True)
    raw.write_text("source", encoding="utf-8")
    os.utime(raw, (int(raw.stat().st_mtime) + 86400, int(raw.stat().st_mtime) + 86400))

    assert "entities/sourced.md" not in maint.stale_pages(wiki_root=wiki)


def test_stale_when_source_mtime_newer_than_page_updated(wiki: Path) -> None:
    _page(
        wiki / "entities" / "sourced.md",
        "Sourced",
        "entity",
        "Sourced page.",
        sources="[raw/articles/source.md]",
        updated=date.today().isoformat(),
    )
    raw = wiki / "raw" / "articles" / "source.md"
    raw.parent.mkdir(parents=True)
    raw.write_text("source", encoding="utf-8")
    os.utime(raw, (int(raw.stat().st_mtime) + 86400, int(raw.stat().st_mtime) + 86400))

    assert "entities/sourced.md" in maint.stale_pages(wiki_root=wiki, check_sources=True)


def test_stale_ignores_missing_source(wiki: Path) -> None:
    _page(
        wiki / "entities" / "sourced.md",
        "Sourced",
        "entity",
        "Sourced page.",
        sources="[raw/articles/missing.md]",
        updated=date.today().isoformat(),
    )
    assert "entities/sourced.md" not in maint.stale_pages(wiki_root=wiki, check_sources=True)
