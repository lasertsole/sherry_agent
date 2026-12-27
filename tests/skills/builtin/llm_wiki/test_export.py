"""L16: deterministic GitHub/repository wiki export."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import export  # noqa: E402

pytestmark = [pytest.mark.unit]


@pytest.fixture
def wiki(tmp_path: Path) -> Path:
    root = tmp_path / "wiki-src"
    (root / "entities").mkdir(parents=True)
    (root / "raw" / "articles").mkdir(parents=True)
    (root / "index.md").write_text("# Index\n\n- [[Apple]]\n", encoding="utf-8")
    (root / "entities" / "Apple.md").write_text(
        "# Apple\n\nSee [index](index.md).\n", encoding="utf-8"
    )
    (root / "SCHEMA.md").write_text("# Schema\n", encoding="utf-8")
    (root / "log.md").write_text("# Log\n", encoding="utf-8")
    (root / "raw" / "articles" / "source.md").write_text("# Source\n", encoding="utf-8")
    return root


def test_github_export_flattens_pages_and_rewrites_links(wiki: Path, tmp_path: Path) -> None:
    target = tmp_path / "github"
    report = export.export_wiki(wiki_root=wiki, target=target, mode="github")

    assert report["pages"] == ["Home.md", "entities__Apple.md"]
    assert (target / "Home.md").read_text(encoding="utf-8").startswith("# Index")
    assert "[Apple](entities__Apple.md)" in (target / "Home.md").read_text(encoding="utf-8")
    assert "[index](Home.md)" in (target / "entities__Apple.md").read_text(encoding="utf-8")
    assert not (target / "raw__articles__source.md").exists()
    assert not (target / "SCHEMA.md").exists()
    assert not (target / "log.md").exists()
    assert (target / export._STATE_FILE).is_file()


def test_raw_relative_links_rewrite_to_flattened_names(wiki: Path, tmp_path: Path) -> None:
    raw = wiki / "raw" / "articles"
    (raw / "README.md").write_text("# README\n\nSee [guide](docs/guide.md).\n", encoding="utf-8")
    (raw / "docs__guide.md").write_text(
        "# Guide\n\nBack [home](README.md) and [missing](../../BENCHMARKS.md).\n",
        encoding="utf-8",
    )
    (raw / "docs__translations__README.md").write_text(
        "# Translation\n\nSee [guide](../guide.md).\n", encoding="utf-8"
    )

    target = tmp_path / "raw-links"
    export.export_wiki(wiki_root=wiki, target=target, mode="github", include_raw=True)

    readme = (target / "raw__articles__README.md").read_text(encoding="utf-8")
    guide = (target / "raw__articles__docs__guide.md").read_text(encoding="utf-8")
    translation = (target / "raw__articles__docs__translations__README.md").read_text(
        encoding="utf-8"
    )
    assert "[guide](raw__articles__docs__guide.md)" in readme
    assert "[home](raw__articles__README.md)" in guide
    assert "[missing](../../BENCHMARKS.md)" in guide
    assert "[guide](raw__articles__docs__guide.md)" in translation


def test_repo_export_preserves_paths_and_adds_chapter_entry(wiki: Path, tmp_path: Path) -> None:
    target = tmp_path / "repo-wiki"
    report = export.export_wiki(wiki_root=wiki, target=target, mode="repo", include_raw=True)

    assert (target / "entities" / "Apple.md").is_file()
    assert (target / "raw" / "articles" / "source.md").is_file()
    assert "[index](../index.md)" in (target / "entities" / "Apple.md").read_text(encoding="utf-8")
    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "## Pages" in readme
    assert "[entities/Apple.md](entities/Apple.md)" in readme
    assert report["mode"] == "repo"


def test_clean_removes_stale_pages(wiki: Path, tmp_path: Path) -> None:
    target = tmp_path / "clean"
    target.mkdir()
    (target / "obsolete.md").write_text("old", encoding="utf-8")
    report = export.export_wiki(wiki_root=wiki, target=target, mode="github", clean=True)
    assert report["removed"] == ["obsolete.md"]
    assert not (target / "obsolete.md").exists()


def test_export_rejects_overlapping_target(wiki: Path) -> None:
    with pytest.raises(ValueError, match="overlap"):
        export.export_wiki(wiki_root=wiki, target=wiki / "nested", mode="github")
    with pytest.raises(ValueError, match="mode"):
        export.export_wiki(wiki_root=wiki, target=wiki.parent / "bad", mode="unknown")
