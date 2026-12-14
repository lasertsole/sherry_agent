"""Tests for the changed-blob size gate."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "checks" / "check_blob_size.py"


@pytest.fixture(scope="module")
def blob_size() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_blob_size", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_allowlist_ignores_comments_and_blanks(blob_size: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "allow.txt"
    path.write_text("# reviewed\nuv.lock\n\nclient/pnpm-lock.yaml\n", encoding="utf-8")
    assert blob_size.parse_allowlist(path) == {"uv.lock", "client/pnpm-lock.yaml"}
    assert blob_size.parse_allowlist(tmp_path / "missing.txt") == set()


def test_evaluate_flags_oversized_changed_blobs(blob_size: ModuleType) -> None:
    blobs = [
        ("small.txt", 10),
        ("exact.bin", 512000),
        ("large.bin", 512001),
        ("uv.lock", 900000),
    ]
    failures = blob_size.evaluate(
        blobs,
        max_bytes=512000,
        allowlist={"uv.lock"},
    )
    assert len(failures) == 1
    assert "large.bin" in failures[0]


def test_evaluate_empty_diff_passes(blob_size: ModuleType) -> None:
    assert blob_size.evaluate([], allowlist=set()) == []


@pytest.mark.parametrize(
    ("event", "base_sha", "before_sha", "head_sha", "expected"),
    [
        ("pull_request", "base1", "before1", "head1", ("base1", "head1")),
        ("push", "", "before1", "head1", ("before1", "head1")),
        ("push", "", "0000000000000000000000000000000000000000", "head1", ("HEAD~1", "head1")),
        ("workflow_dispatch", "", "", "", ("HEAD~1", "HEAD")),
    ],
)
def test_resolve_range(
    blob_size: ModuleType,
    event: str,
    base_sha: str,
    before_sha: str,
    head_sha: str,
    expected: tuple[str, str],
) -> None:
    assert (
        blob_size.resolve_range(
            event,
            base_sha=base_sha,
            before_sha=before_sha,
            head_sha=head_sha,
        )
        == expected
    )


def test_git_range_and_binary_file(
    blob_size: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo)]

    def run(*args: str) -> str:
        return subprocess.run(
            [*git, *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    run("init", "-q")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    run("add", "base.txt")
    run("commit", "-q", "-m", "base")
    base = run("rev-parse", "HEAD").strip()

    (repo / "asset.bin").write_bytes(b"\x00" * 512001)
    run("add", "asset.bin")
    run("commit", "-q", "-m", "large binary")
    head = run("rev-parse", "HEAD").strip()

    (repo / "TODO").mkdir()
    (repo / "TODO" / "中文计划.md").write_text("plan\n", encoding="utf-8")
    run("add", "TODO/中文计划.md")
    run("commit", "-q", "-m", "unicode path")
    head = run("rev-parse", "HEAD").strip()

    assert blob_size.changed_files(repo, base, head) == ["TODO/中文计划.md", "asset.bin"]
    assert blob_size.collect_blobs(repo, base, head) == [
        ("TODO/中文计划.md", 5),
        ("asset.bin", 512001),
    ]
    allowlist = tmp_path / "allowlist.txt"
    allowlist.write_text("# empty\n", encoding="utf-8")
    rc = blob_size.main(
        [
            "--base",
            base,
            "--head",
            head,
            "--repo",
            str(repo),
            "--allowlist",
            str(allowlist),
        ]
    )
    assert rc == 1
    assert "asset.bin" in capsys.readouterr().err
