"""Tests for the advisory code_wiki verification gate."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "checks" / "check_wiki_verify.py"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_wiki_verify", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_extract_sources_and_mermaid_blocks(gate: ModuleType) -> None:
    content = (
        '---\nsources: ["pkg/base.py", "pkg/child.py"]\n---\n'
        "```mermaid\nclassDiagram\n  class Base\n```\n"
    )
    blocks, unclosed = gate.extract_mermaid_blocks(content)

    assert gate.extract_sources(content) == ["pkg/base.py", "pkg/child.py"]
    assert len(blocks) == 1
    assert "class Base" in blocks[0][1]
    assert unclosed is False


def test_check_page_flags_missing_source_unknown_class_and_wikilinks(
    gate: ModuleType, tmp_path: Path
) -> None:
    content = (
        '---\nsources: ["pkg/ghost.py"]\n---\n'
        "```mermaid\nclassDiagram\n  class Ghost\n```\n"
        "See [[README]].\n"
    )

    findings = gate.check_page(
        rel_path="modules/pkg.md",
        content=content,
        source_path=tmp_path,
        valid_labels={"base"},
        link_style="markdown",
    )

    kinds = {item["kind"] for item in findings}
    assert kinds == {"missing_source", "unknown_class", "wikilink_residue"}


def test_scan_state_clean_export_has_no_findings(gate: ModuleType, tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "pkg").mkdir(parents=True)
    (source / "pkg" / "base.py").write_text("class Base: pass\n", encoding="utf-8")
    db = tmp_path / "index.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE symbols (id INTEGER PRIMARY KEY, name TEXT, file_path TEXT, kind TEXT)"
    )
    conn.execute(
        "INSERT INTO symbols(name, file_path, kind) VALUES ('Base', 'pkg/base.py', 'class')"
    )
    conn.commit()
    conn.close()
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "module.md").write_text(
        '---\nsources: ["pkg/base.py"]\n---\n```mermaid\nclassDiagram\n  class Base\n```\n',
        encoding="utf-8",
    )
    state = wiki / ".codewiki-state.json"
    state.write_text(
        json.dumps(
            {
                "source_db": str(db),
                "source_path": str(source),
                "link_style": "markdown",
                "modules_documented": ["pkg"],
            }
        ),
        encoding="utf-8",
    )

    report = gate.scan_state(state)

    assert report["findings"] == []


def test_main_advisory_and_strict(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(
        gate, "scan_wiki", lambda _target: {"findings": [{"kind": "x"}], "notes": []}
    )

    assert gate.main([str(Path("wiki"))]) == 0
    assert "findings: 1" in capsys.readouterr().out
    assert gate.main(["--strict", str(Path("wiki"))]) == 1
    assert "finding(s)" in capsys.readouterr().err
