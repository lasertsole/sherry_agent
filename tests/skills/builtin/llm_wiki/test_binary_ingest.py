"""Binary/multimodal llm_wiki ingest (office stdlib readers + dispatch)."""

from __future__ import annotations

import io
import sys
import hashlib
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import graph, ingest  # noqa: E402

pytestmark = [pytest.mark.unit]

SEMANTICS_JSON = (
    '{"entities": [{"name": "Apple", "type": "org"}, '
    '{"name": "Galaxy", "type": "product"}], '
    '"relations": [{"src": "Apple", "dst": "Galaxy", "type": "makes", '
    '"confidence": "EXTRACTED", "evidence": "Apple makes the Galaxy."}]}'
)


def _docx_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Hello</w:t></w:r><w:r><w:t> world</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Second paragraph</w:t></w:r></w:p></w:body></w:document>",
        )
    return buffer.getvalue()


def _xlsx_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Alpha</t></si><si><t>Beta</t></si></sst>",
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row><c t="s"><v>0</v></c><c><v>42</v></c></row>'
            '<row><c t="s"><v>1</v></c></row></sheetData></worksheet>',
        )
    return buffer.getvalue()


def test_docx_reader_extracts_paragraph_text():
    assert ingest._extract_docx(_docx_bytes()) == "Hello world\nSecond paragraph"


def test_xlsx_reader_resolves_shared_strings_and_numbers():
    assert ingest._extract_xlsx(_xlsx_bytes()) == "Alpha\t42\nBeta"


def test_save_binary_source_writes_markdown_and_refreshes_the_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    async def fake_semantics(text: str) -> str:
        assert "Apple makes the Galaxy" in text
        return SEMANTICS_JSON

    monkeypatch.setattr(
        ingest, "_extract_text", lambda data, kind: ("Apple makes the Galaxy.", None)
    )
    monkeypatch.setattr(ingest, "_semantics_async", fake_semantics)

    result = ingest.save_binary_source(
        b"binary",
        "docx",
        source_url="https://example.test/a",
        filename="paper.docx",
        wiki_root=tmp_path,
    )

    assert result["success"] is True
    assert result["category"] == "articles"
    written = Path(result["file_path"])
    assert written == tmp_path / "raw" / "articles" / "paper.md"
    text = written.read_text(encoding="utf-8")
    assert "content_type: docx" in text
    assert "extracted_relations" in text
    assert "Apple makes the Galaxy." in text
    assert (tmp_path / ".wiki_graph.db").is_file()
    stats = graph.graph_stats(wiki_root=tmp_path)
    assert stats["nodes"] >= 2
    assert stats["edges"] >= 1


def test_save_binary_source_routes_images_to_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    async def fake_semantics(text: str) -> str:
        return '{"entities": [], "relations": []}'

    monkeypatch.setattr(ingest, "_extract_image", lambda data, suffix: "A photo of an apple.")
    monkeypatch.setattr(ingest, "_semantics_async", fake_semantics)

    result = ingest.save_binary_source(b"\x89PNG", "png", filename="photo.png", wiki_root=tmp_path)

    assert result["success"] is True
    assert result["category"] == "assets"
    assert (tmp_path / "raw" / "assets" / "photo.md").is_file()


def test_save_binary_source_fails_cleanly(tmp_path: Path):
    assert ingest.save_binary_source(b"", "pdf", wiki_root=tmp_path)["success"] is False
    unsupported = ingest.save_binary_source(b"x", "tiff", wiki_root=tmp_path)
    assert unsupported["success"] is False
    assert "unsupported content_type" in unsupported["error"]


def test_semantics_failure_is_fail_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def boom(text: str) -> str:
        raise RuntimeError("provider down")

    monkeypatch.setattr(ingest, "_extract_text", lambda data, kind: ("text", None))
    monkeypatch.setattr(ingest, "_run_async", boom)

    result = ingest.save_binary_source(b"x", "txt", filename="note.txt", wiki_root=tmp_path)
    assert result["success"] is True
    assert result["entities"] == []
    assert result["relations"] == []


def test_save_source_dedups_same_sha256(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "get_wiki_path", lambda _tenant=None: tmp_path)
    first = ingest.save_source("same content", "articles", filename="first.md", auto_maintain=False)
    second = ingest.save_source(
        "same content", "articles", filename="second.md", auto_maintain=False
    )
    assert first["success"] is True
    assert second["deduped"] is True
    assert second["file_path"] == first["file_path"]
    assert len(list((tmp_path / "raw" / "articles").glob("*.md"))) == 1


def test_save_source_keeps_different_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest, "get_wiki_path", lambda _tenant=None: tmp_path)
    ingest.save_source("one", "articles", filename="one.md", auto_maintain=False)
    second = ingest.save_source("two", "articles", filename="two.md", auto_maintain=False)
    assert second.get("deduped") is not True
    assert len(list((tmp_path / "raw" / "articles").glob("*.md"))) == 2


def test_save_source_updates_index_and_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "get_wiki_path", lambda _tenant=None: tmp_path)
    ingest.save_source("new source", "articles", filename="new.md")
    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    log = (tmp_path / "log.md").read_text(encoding="utf-8")
    assert "[[new]]" in index
    assert "ingest | new.md" in log


def test_save_source_auto_maintain_false_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest, "get_wiki_path", lambda _tenant=None: tmp_path)
    ingest.save_source("new source", "articles", filename="new.md", auto_maintain=False)
    assert not (tmp_path / "index.md").exists()
    assert not (tmp_path / "log.md").exists()


def test_save_binary_dedups_before_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_dir = tmp_path / "raw" / "articles"
    raw_dir.mkdir(parents=True)
    digest = hashlib.sha256(b"binary").hexdigest()
    (raw_dir / "cached.md").write_text(f"---\nsha256: {digest}\n---\n\ncached", encoding="utf-8")

    def fail_extract(*args, **kwargs):
        raise AssertionError("duplicate payload must not be extracted")

    monkeypatch.setattr(ingest, "_extract_text", fail_extract)
    result = ingest.save_binary_source(b"binary", "docx", filename="new.docx", wiki_root=tmp_path)
    assert result["deduped"] is True
    assert result["file_path"] == str(raw_dir / "cached.md")


def test_save_search_result_frontmatter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "get_wiki_path", lambda _tenant=None: tmp_path)
    result = ingest.save_search_result(
        "https://example.test/a",
        "fetched article",
        query="best wiki tool",
        auto_maintain=False,
    )
    text = Path(result["file_path"]).read_text(encoding="utf-8")
    assert "source_url: https://example.test/a" in text
    assert "research_query: best wiki tool" in text
    assert "source_type: web_search" in text
    assert "fetched article" in text


def test_save_search_result_dedups_with_save_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest, "get_wiki_path", lambda _tenant=None: tmp_path)
    first = ingest.save_source("same content", "articles", "one.md", auto_maintain=False)
    second = ingest.save_search_result(
        "https://example.test/a", "same content", auto_maintain=False
    )
    assert second["deduped"] is True
    assert second["file_path"] == first["file_path"]
