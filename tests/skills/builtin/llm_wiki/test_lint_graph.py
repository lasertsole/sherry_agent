"""Lint keeps its original report and appends the explicit-graph metrics (L7)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import search  # noqa: E402

pytestmark = [pytest.mark.unit]

ORIGINAL_KEYS = {
    "orphan_pages",
    "broken_links",
    "index_completeness",
    "frontmatter_issues",
    "large_pages",
    "total_pages",
    "errors",
}


@pytest.fixture()
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "wiki"
    (root / "entities").mkdir(parents=True)
    (root / "concepts").mkdir(parents=True)
    (root / "entities" / "apple.md").write_text(
        "---\ntitle: Apple\ncreated: 2026-01-01\nupdated: 2026-01-01\ntype: entity\ntags: [x]\n"
        "---\n\nApple makes the [[Battery|INFERRED]].\n"
        "See [Samsung](../concepts/samsung.md) and the `Widget` component.\n",
        encoding="utf-8",
    )
    (root / "concepts" / "samsung.md").write_text(
        "---\ntitle: Samsung\ncreated: 2026-01-01\nupdated: 2026-01-01\ntype: concept\n"
        "tags: [x]\n---\n\nSamsung builds phones.\n",
        encoding="utf-8",
    )
    (root / "concepts" / "guess.md").write_text(
        "---\ntitle: Guess\ncreated: 2026-01-01\nupdated: 2026-01-01\ntype: concept\n"
        "tags: [x]\n---\n\nMaybe [[Battery|INFERRED]] powers it.\n",
        encoding="utf-8",
    )
    (root / "concepts" / "battery.md").write_text(
        "---\ntitle: Battery\ncreated: 2026-01-01\nupdated: 2026-01-01\ntype: concept\n"
        "tags: [x]\n---\n\nBattery is used by [[Apple]].\n",
        encoding="utf-8",
    )
    (root / "index.md").write_text("# Index\n\n- [[Apple]]\n", encoding="utf-8")
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: root)
    return root


def test_lint_report_keeps_the_original_keys_and_appends_graph(wiki: Path):
    report = search.lint_wiki()

    assert ORIGINAL_KEYS <= set(report)
    assert report["total_pages"] == 4
    assert report["frontmatter_issues"] == []
    graph = report["graph"]
    assert graph["available"] is True
    assert graph["nodes"] >= 2
    assert graph["edges"] >= 2
    assert graph["components"] >= 1
    assert graph["largest_component"] >= 2
    assert graph["confidence"].get("EXTRACTED", 0) >= 1
    assert graph["confidence"].get("INFERRED", 0) >= 1
    assert graph["god_nodes"]
    flagged = {page["file"] for page in graph["low_confidence_pages"]}
    assert flagged == {"concepts/guess.md"}


def test_lint_graph_section_is_fail_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "missing"
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: root)
    report = search.lint_wiki()
    assert ORIGINAL_KEYS <= set(report)
    assert report["graph"]["available"] is False


def _page(root: Path, rel: str, body: str, tags: str = "[alpha]") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: {Path(rel).stem}\ncreated: 2026-01-01\nupdated: 2026-01-01\n"
        f"type: entity\ntags: {tags}\n---\n\n{body}\n",
        encoding="utf-8",
    )


def test_lint_flags_broken_inline_link(wiki: Path):
    _page(wiki, "entities/inline.md", "See [x](missing.md).")
    report = search.lint_wiki()
    assert {"source": "entities/inline.md", "target": "missing"} in report["broken_links"]


def test_lint_keeps_external_inline_link(wiki: Path):
    _page(wiki, "entities/external.md", "See [a](https://example.com/x).")
    report = search.lint_wiki()
    assert not [item for item in report["broken_links"] if item["source"] == "entities/external.md"]


def test_lint_flags_tag_not_in_taxonomy(wiki: Path):
    (wiki / "SCHEMA.md").write_text(
        "## Tag Taxonomy\n- alpha\n- beta\n\nRule: every tag must appear here.\n",
        encoding="utf-8",
    )
    _page(wiki, "entities/tagged.md", "Body [[Apple]].", tags="[alpha, gamma]")
    report = search.lint_wiki()
    assert {
        "file": "entities/tagged.md",
        "issue": "tag_not_in_taxonomy",
        "tag": "gamma",
    } in report["tag_audit"]


def test_lint_taxonomy_empty_skips_check(wiki: Path):
    (wiki / "SCHEMA.md").write_text(
        "## Tag Taxonomy\n[Define 10-20 tags here.]\n\nRule: use only these tags.\n",
        encoding="utf-8",
    )
    _page(wiki, "entities/tagged.md", "Body [[Apple]].", tags="[gamma]")
    report = search.lint_wiki()
    assert not [item for item in report["tag_audit"] if item.get("issue") == "tag_not_in_taxonomy"]


def test_lint_flags_low_crossref(wiki: Path):
    report = search.lint_wiki()
    assert {"file": "concepts/samsung.md", "outbound": 0} in report["crossref_issues"]


def test_lint_flags_broken_provenance(wiki: Path):
    _page(wiki, "entities/prov.md", "Claim ^[raw/articles/missing.md] here.")
    report = search.lint_wiki()
    assert {
        "file": "entities/prov.md",
        "target": "raw/articles/missing.md",
    } in report["provenance_issues"]


def test_lint_provenance_valid_passes(wiki: Path):
    raw = wiki / "raw" / "articles" / "present.md"
    raw.parent.mkdir(parents=True)
    raw.write_text("raw source", encoding="utf-8")
    _page(wiki, "entities/prov.md", "Claim ^[raw/articles/present.md] here.")
    report = search.lint_wiki()
    assert not [item for item in report["provenance_issues"] if item["file"] == "entities/prov.md"]


def test_lint_dict_format_backward_compatible(wiki: Path):
    assert isinstance(search.lint_wiki(format="dict"), dict)


def test_lint_markdown_format_has_severity_sections(wiki: Path):
    rendered = search.lint_wiki(format="markdown")
    assert isinstance(rendered, str)
    assert "## High" in rendered
    assert "## Medium" in rendered
    assert "## Low" in rendered


def test_lint_text_format_lists_high_first(wiki: Path):
    rendered = search.lint_wiki(format="text")
    assert isinstance(rendered, str)
    assert rendered.index("[High]") < rendered.index("[Medium]") < rendered.index("[Low]")
