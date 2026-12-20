"""L18: opt-in entity-page enrichment through the skill's own LLM seam."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import enrich, entities  # noqa: E402

pytestmark = [pytest.mark.unit]


def _stub_with_source(tmp_path: Path) -> Path:
    source = tmp_path / "raw" / "articles" / "paper.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "---\nsource_url: manual\n---\n"
        "Apple makes phones in Cupertino.\nApple was founded in 1976.\n",
        encoding="utf-8",
    )
    entities.ensure_entity_stubs(
        [{"name": "Apple", "type": "org"}],
        wiki_root=tmp_path,
        source="raw/articles/paper.md",
    )
    return tmp_path / "entities" / "Apple.md"


def test_enrich_rewrites_auto_generated_page_with_grounded_prose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = _stub_with_source(tmp_path)

    async def fake_enrich(name: str, entity_type: str, source_text: str) -> str:
        assert name == "Apple"
        assert entity_type == "org"
        assert "Apple makes phones in Cupertino." in source_text
        return json.dumps(
            {
                "summary": "Apple is a company that makes phones.",
                "evidence": "Apple makes phones in Cupertino. (raw/articles/paper.md)",
            }
        )

    monkeypatch.setattr(enrich, "_enrich_async", fake_enrich)

    result = enrich.enrich_entity_pages(wiki_root=tmp_path)

    assert result["candidates"] == 1
    assert result["enriched"] == ["entities/Apple.md"]
    assert result["failed"] == []
    text = stub.read_text(encoding="utf-8")
    assert "Apple is a company that makes phones." in text
    assert "Apple makes phones in Cupertino. (raw/articles/paper.md)" in text
    assert enrich.ENRICHED_MARKER in text
    assert "enriched: true" in text


def test_enrich_leaves_manual_pages_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entities_dir = tmp_path / "entities"
    entities_dir.mkdir(parents=True)
    page = entities_dir / "Manual.md"
    page.write_text("---\ntype: entity\n---\n# Manual\n\nhand written\n", encoding="utf-8")

    async def unexpected(*args: object) -> str:
        raise AssertionError("manual pages must not call the model")

    monkeypatch.setattr(enrich, "_enrich_async", unexpected)

    result = enrich.enrich_entity_pages(wiki_root=tmp_path)

    assert result == {"candidates": 0, "enriched": [], "skipped": [], "failed": []}
    assert page.read_text(encoding="utf-8").endswith("hand written\n")


def test_enrich_fails_open_when_the_model_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = _stub_with_source(tmp_path)
    before = stub.read_text(encoding="utf-8")

    async def broken(*args: object) -> str:
        raise RuntimeError("model offline")

    monkeypatch.setattr(enrich, "_enrich_async", broken)

    result = enrich.enrich_entity_pages(wiki_root=tmp_path)

    assert result["enriched"] == []
    assert result["failed"] == [{"path": "Apple.md", "reason": "model_unavailable_or_invalid"}]
    assert stub.read_text(encoding="utf-8") == before
