"""Unit tests for the non-English comment gate.

The gate's contract: block Unicode LETTERS outside ASCII in comments and
docstrings, while leaving string literals (keyword lists, prompts, fixtures)
alone. These tests pin the per-format parsing, the noqa exemption and the CLI
exit codes.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_GATE_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "checks" / "check_no_chinese_comments.py"
)


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_no_chinese_comments", _GATE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


class TestLetters:
    def test_ascii_is_clean(self, gate: ModuleType) -> None:
        assert gate.has_non_english_letters("plain English 123") is False

    def test_typographic_symbols_are_not_letters(self, gate: ModuleType) -> None:
        assert gate.has_non_english_letters("a → b — c ✓ ★ …") is False

    def test_cjk_and_accented_latin_are_letters(self, gate: ModuleType) -> None:
        assert gate.has_non_english_letters("中文") is True
        assert gate.has_non_english_letters("café") is True
        assert gate.has_non_english_letters("한국어") is True


class TestPython:
    def test_a_comment_is_flagged(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.py", "x = 1  # 中文\n")
        assert [v.line for v in gate.scan_file(path)] == [1]

    def test_a_string_literal_is_not_a_comment(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.py", 'KEYWORDS = ["中文", "修复"]\n')
        assert gate.scan_file(path) == []

    def test_a_module_docstring_is_flagged(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.py", '"""中文 docstring."""\n')
        assert gate.scan_file(path) != []

    def test_an_assigned_triple_quoted_string_is_data(
        self, gate: ModuleType, tmp_path: Path
    ) -> None:
        path = _write(tmp_path, "a.py", 'PROMPT = """中文 prompt"""\n')
        assert gate.scan_file(path) == []

    def test_the_noqa_marker_exempts(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.py", "# 中文  # noqa: non-en-comment\n")
        assert gate.scan_file(path) == []


class TestWeb:
    def test_a_line_comment_is_flagged(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.ts", "// 中文\nconst a = 1;\n")
        assert [v.line for v in gate.scan_file(path)] == [1]

    def test_a_url_inside_a_string_is_not_a_comment(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.ts", 'const url = "https://例え.example/x";\n')
        assert gate.scan_file(path) == []

    def test_a_block_comment_reports_its_offending_line(
        self, gate: ModuleType, tmp_path: Path
    ) -> None:
        path = _write(tmp_path, "a.css", "/*\n * 中文\n */\n")
        assert [v.line for v in gate.scan_file(path)] == [2]

    def test_an_html_comment_is_flagged(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.vue", "<!-- 中文 -->\n<template><div /></template>\n")
        assert [v.line for v in gate.scan_file(path)] == [1]

    def test_the_noqa_marker_exempts(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.ts", "// 中文 // noqa: non-en-comment\n")
        assert gate.scan_file(path) == []


class TestConfig:
    def test_a_yaml_comment_is_flagged(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, "a.yml", "key: 1 # 中文\n")
        assert [v.line for v in gate.scan_file(path)] == [1]

    def test_a_hash_inside_a_quoted_value_is_not_a_comment(
        self, gate: ModuleType, tmp_path: Path
    ) -> None:
        path = _write(tmp_path, "a.yml", 'key: "value # 中文"\n')
        assert gate.scan_file(path) == []

    def test_a_dotenv_file_is_detected_by_name(self, gate: ModuleType, tmp_path: Path) -> None:
        path = _write(tmp_path, ".env", "## 中文\nKEY=value\n")
        assert [v.line for v in gate.scan_file(path)] == [1]


class TestCli:
    def test_a_dirty_file_fails(
        self, gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dirty = _write(tmp_path, "dirty.py", "# 中文\n")
        monkeypatch.setattr(gate, "_candidate_files", lambda staged: [dirty])
        assert gate.main(["--all"]) == 1

    def test_a_clean_file_passes(
        self, gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clean = _write(tmp_path, "clean.py", "# English only\n")
        monkeypatch.setattr(gate, "_candidate_files", lambda staged: [clean])
        assert gate.main(["--all"]) == 0
