"""Tests for the advisory code_wiki staleness gate."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "checks" / "check_wiki_staleness.py"
)


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_wiki_staleness", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_extract_sources_strips_relative_prefix(gate: ModuleType) -> None:
    content = '---\nsources: ["./pkg/base.py", "pkg/child.py"]\n---\n'
    assert gate.extract_sources(content) == ["pkg/base.py", "pkg/child.py"]


def test_git_changed_files_uses_state_sha(
    gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    captured: dict = {}

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["args"] = args[0]
        return subprocess.CompletedProcess(args[0], 0, "pkg/base.py\n", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)

    changed = gate.git_changed_files(source, "abc123")

    assert changed == ["pkg/base.py"]
    assert captured["args"][-3:] == ["diff", "--name-only", "abc123", "HEAD"][-3:]


def test_mtime_changed_files_flags_newer_sources(gate: ModuleType, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    target = source / "pkg" / "base.py"
    target.parent.mkdir()
    target.write_text("x", encoding="utf-8")
    old = time.time() - 3600
    os.utime(target, (old, old))

    assert gate.mtime_changed_files(source, "2020-01-01T00:00:00+00:00", ["pkg/base.py"]) == {
        "pkg/base.py"
    }


def test_scan_state_flags_a_stale_page(
    gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "module.md").write_text(
        '---\nsources: ["pkg/base.py"]\n---\n# Module\n', encoding="utf-8"
    )
    state = wiki / ".codewiki-state.json"
    state.write_text(
        json.dumps({"source_path": str(source), "source_sha": "abc", "generated_at": "2026-01-01"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(gate, "git_changed_files", lambda _path, _sha: ["pkg/base.py"])

    report = gate.scan_state(state)

    assert report["findings"] == [{"file": "module.md", "source": "pkg/base.py"}]


def test_main_advisory_and_strict(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(
        gate,
        "scan_wiki",
        lambda _target: {"findings": [{"file": "a.md", "source": "b.py"}], "notes": []},
    )

    assert gate.main([str(Path("wiki"))]) == 0
    assert "stale pages: 1" in capsys.readouterr().out
    assert gate.main(["--strict", str(Path("wiki"))]) == 1
    assert "stale page(s)" in capsys.readouterr().err
