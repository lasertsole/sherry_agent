"""L13 namespace isolation and L11 entity stubs."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import core, entities, ingest  # noqa: E402

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean_namespace():
    token = core.set_wiki_namespace(None)
    yield
    core.reset_wiki_namespace(token)


def test_namespace_selects_isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHERRY_WIKI_DIR", str(tmp_path / "wikis"))
    assert core.get_wiki_path() == (tmp_path / "wikis").resolve()

    token = core.set_wiki_namespace("alpha")
    try:
        assert core.get_wiki_path() == (tmp_path / "wikis" / "llm-wiki-alpha").resolve()
        assert (
            core.get_wiki_path("tenant-a")
            == (tmp_path / "wikis" / "llm-wiki-alpha" / "tenant-a").resolve()
        )
        (core.get_wiki_path() / "entities").mkdir(parents=True)
        assert (tmp_path / "wikis" / "llm-wiki-alpha" / "entities").is_dir()
    finally:
        core.reset_wiki_namespace(token)

    assert core.get_wiki_path() == (tmp_path / "wikis").resolve()
    assert (tmp_path / "wikis" / "llm-wiki-alpha" / "entities").is_dir()


def test_namespace_rejects_unsafe_names() -> None:
    with pytest.raises(ValueError, match="wiki namespace"):
        core.set_wiki_namespace("../escape")


def test_entity_stubs_are_idempotent_and_link_back_to_source(tmp_path: Path) -> None:
    first = entities.ensure_entity_stubs(
        [{"name": "Apple", "type": "org"}, {"name": "Galaxy", "type": "product"}],
        wiki_root=tmp_path,
        source="raw/articles/paper.md",
    )
    assert first == ["entities/Apple.md", "entities/Galaxy.md"]
    stub = tmp_path / "entities" / "Apple.md"
    text = stub.read_text(encoding="utf-8")
    assert "type: entity" in text
    assert "entity_type: org" in text
    assert "sources: [raw/articles/paper.md]" in text
    assert "[[paper]]" in text
    assert "[[SCHEMA]]" in text
    assert "## Summary" in text
    assert "## Evidence" in text
    assert "Apple is an extracted org entity." in text
    assert "summary: " in text

    stub.write_text("manual edit\n", encoding="utf-8")
    again = entities.ensure_entity_stubs(
        [{"name": "Apple", "type": "org"}], wiki_root=tmp_path, source="raw/articles/new.md"
    )
    assert again == []
    assert stub.read_text(encoding="utf-8") == "manual edit\n"


def test_entity_pages_use_extracted_summary_and_evidence(tmp_path: Path) -> None:
    created = entities.ensure_entity_stubs(
        [
            {
                "name": "Nova",
                "type": "project",
                "summary": "Nova ships a retrieval layer.\nIt is alpha.",
                "evidence": "README states Nova ships a retrieval layer.",
            }
        ],
        wiki_root=tmp_path,
        source="raw/articles/nova.md",
    )

    assert created == ["entities/Nova.md"]
    text = (tmp_path / "entities" / "Nova.md").read_text(encoding="utf-8")
    assert "Nova ships a retrieval layer. It is alpha." in text
    assert "> README states Nova ships a retrieval layer." in text
    assert 'summary: "Nova ships a retrieval layer. It is alpha."' in text


def test_binary_ingest_generates_stubs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_semantics(text: str) -> str:
        return '{"entities": [{"name": "Apple", "type": "org"}], "relations": []}'

    monkeypatch.setattr(ingest, "_extract_text", lambda data, kind: ("Apple makes phones.", None))
    monkeypatch.setattr(ingest, "_semantics_async", fake_semantics)
    result = ingest.save_binary_source(b"binary", "docx", filename="paper.docx", wiki_root=tmp_path)
    assert result["entity_stubs"] == ["entities/Apple.md"]
    assert (tmp_path / "entities" / "Apple.md").is_file()
