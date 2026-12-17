"""llm_wiki search/lint/graph exclude embedded code_wiki trees."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import graph, search  # noqa: E402

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "llm-wiki"
    (root / "entities").mkdir(parents=True)
    (root / "concepts").mkdir(parents=True)
    (root / "entities" / "apple.md").write_text(
        "---\ntitle: Apple\ncreated: 2026-01-01\nupdated: 2026-01-01\n"
        "type: entity\ntags: [x]\n---\n\nApple links [[Battery]].\n",
        encoding="utf-8",
    )
    (root / "concepts" / "battery.md").write_text(
        "---\ntitle: Battery\ncreated: 2026-01-01\nupdated: 2026-01-01\n"
        "type: concept\ntags: [x]\n---\n\nBattery links [[Apple]].\n",
        encoding="utf-8",
    )
    code_tree = root / "code-wiki" / "demo"
    (code_tree / "modules").mkdir(parents=True)
    (code_tree / ".codewiki-state.json").write_text("{}", encoding="utf-8")
    (code_tree / "README.md").write_text(
        "---\ntitle: Demo\ntype: overview\n---\n\norphan code docs\n", encoding="utf-8"
    )
    (code_tree / "modules" / "pkg.md").write_text(
        "---\ntitle: pkg\ntype: module\n---\n\norphan module\n", encoding="utf-8"
    )
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: root)
    return root


def test_lint_excludes_code_wiki_pages(wiki: Path) -> None:
    report = search.lint_wiki()

    assert report["total_pages"] == 2
    assert all("code-wiki" not in page for page in report["orphan_pages"])


def test_search_excludes_code_wiki_pages(wiki: Path) -> None:
    results = search.search_wiki("orphan")

    assert results == []


def test_graph_excludes_code_wiki_pages(wiki: Path) -> None:
    result = graph.build_wiki_graph(force=True, wiki_root=wiki)

    assert result["nodes"] == 2
    assert result["errors"] == []
