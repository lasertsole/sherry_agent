"""Tests for the advisory Mermaid syntax gate."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "checks" / "check_mermaid.py"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_mermaid", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_extract_blocks_reads_four_backtick_fence(gate: ModuleType, tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text("# P\n\n````mermaid\nflowchart TD\n A-->B\n````\n", encoding="utf-8")
    blocks = gate.extract_blocks([page])
    assert len(blocks) == 1
    assert blocks[0]["line"] == 4
    assert "flowchart TD" in blocks[0]["text"]


def test_extract_blocks_skips_non_mermaid_fence(gate: ModuleType, tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text("```python\nprint('x')\n```\n", encoding="utf-8")
    assert gate.extract_blocks([page]) == []


def test_parse_blocks_sends_blocks_and_returns_results(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict = {}

    class FakeCompleted:
        returncode = 0
        stderr = ""

        @property
        def stdout(self) -> str:
            return '{"results": [{"file": "x.md", "line": 1, "ok": true}]}'

    def fake_run(cmd: list[str], **kwargs: object) -> FakeCompleted:
        captured["cmd"] = cmd
        captured["input"] = json.loads(str(kwargs["input"]))
        return FakeCompleted()

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    payload = gate.parse_blocks([{"file": "x.md", "line": 1, "text": "flowchart TD\n A-->B"}])
    assert captured["cmd"][0] == "node"
    assert captured["input"]["blocks"][0]["file"] == "x.md"
    assert payload["results"][0]["ok"] is True


@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / "client" / "node_modules").is_dir(),
    reason="client/node_modules not installed in this environment",
)
def test_parse_blocks_integration_with_real_mermaid(gate: ModuleType, tmp_path: Path) -> None:
    good = tmp_path / "good.md"
    good.write_text("```mermaid\nflowchart TD\n A-->B\n```\n", encoding="utf-8")
    bad = tmp_path / "bad.md"
    bad.write_text("```mermaid\ngraph TD\n A-->>\n```\n", encoding="utf-8")
    payload = gate.parse_blocks(gate.extract_blocks([good, bad]))
    results = payload.get("results") or []
    assert len(results) == 2
    assert results[0]["ok"] is True
    assert results[1]["ok"] is False


def test_format_report_markdown_lists_errors(gate: ModuleType) -> None:
    payload = {
        "results": [
            {"file": "wiki/a.md", "line": 3, "ok": False, "error": "Parse error"},
            {"file": "wiki/b.md", "line": 9, "ok": True},
        ]
    }
    report = gate.format_report(payload, "markdown", 2)
    assert "1 error" in report
    assert "wiki/a.md:3" in report
    assert "wiki/b.md" not in report


def test_check_strict_exits_one_on_parse_error(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(gate, "discover_paths", lambda _: [])
    monkeypatch.setattr(
        gate,
        "extract_blocks",
        lambda _: [{"file": "x.md", "line": 1, "text": "graph TD\n A-->>"}],
    )
    monkeypatch.setattr(
        gate,
        "parse_blocks",
        lambda _: {"results": [{"file": "x.md", "line": 1, "ok": False, "error": "bad"}]},
    )
    assert gate.main(["--strict"]) == 1
    captured = capsys.readouterr()
    assert "x.md:1" in captured.out
    assert "parse error" in captured.err


def test_check_advisory_exits_zero_on_parse_error(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(gate, "discover_paths", lambda _: [])
    monkeypatch.setattr(
        gate,
        "extract_blocks",
        lambda _: [{"file": "x.md", "line": 1, "text": "bad"}],
    )
    monkeypatch.setattr(
        gate,
        "parse_blocks",
        lambda _: {"results": [{"file": "x.md", "line": 1, "ok": False, "error": "bad"}]},
    )
    assert gate.main([]) == 0


def test_check_parser_error_does_not_block_strict(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(gate, "discover_paths", lambda _: [])
    monkeypatch.setattr(gate, "extract_blocks", lambda _: [])
    monkeypatch.setattr(gate, "parse_blocks", lambda _: {"error": "mermaid unavailable"})
    assert gate.main(["--strict"]) == 0
    assert "parser-error" in capsys.readouterr().out
