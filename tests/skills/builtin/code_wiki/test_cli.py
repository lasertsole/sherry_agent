"""Tests for the code_wiki package CLI."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.tools.code_intel import CodeIndexer  # noqa: E402
from config.features.agent_side import CODE_INTEL  # noqa: E402
from skills.builtin.code_wiki.scripts import core  # noqa: E402
from skills.builtin.code_wiki.scripts.__main__ import main  # noqa: E402

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def repo_db(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    files = {
        "pkg/base.py": "class Base:\n    pass\n\ndef helper():\n    return 1\n",
        "pkg/extra.py": "def first():\n    return 1\n\ndef second():\n    return 2\n",
        "chain/node.py": "def chain():\n    return 1\n",
        "chain/extra.py": "def left():\n    return 1\n\ndef right():\n    return 2\n",
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    db = repo / ".codeintel" / "index.db"
    result = CodeIndexer(str(db), CODE_INTEL).index_directory(repo)
    assert result.errors == []
    return repo, db


def _invoke(repo: Path, db: Path, target: Path, *extra: str) -> tuple[int, dict]:
    buffer = io.StringIO()
    original = sys.stdout
    sys.stdout = buffer
    try:
        code = main(
            [
                "--repo-root",
                str(repo),
                "--db-path",
                str(db),
                "--repo-name",
                "demo",
                "--target",
                str(target),
                "--format",
                "json",
                *extra,
            ]
        )
    finally:
        sys.stdout = original
    return code, json.loads(buffer.getvalue())


def test_cli_exports_to_target(repo_db: tuple[Path, Path], tmp_path: Path) -> None:
    repo, db = repo_db
    target = tmp_path / "wiki"

    code, payload = _invoke(repo, db, target)

    assert code == 0
    assert payload["export"]["fallback"] is False
    assert (target / "demo" / "README.md").is_file()


def test_cli_markdown_and_chapter_mode(repo_db: tuple[Path, Path], tmp_path: Path) -> None:
    repo, db = repo_db
    target = tmp_path / "wiki"

    _invoke(repo, db, target, "--chapter-mode")

    index = (target / "demo" / "index.md").read_text(encoding="utf-8")
    assert "[README](README.md)" in index
    assert list((target / "demo" / "modules").glob("*/README.md"))


def test_cli_clean_removes_orphan(repo_db: tuple[Path, Path], tmp_path: Path) -> None:
    repo, db = repo_db
    target = tmp_path / "wiki"
    _invoke(repo, db, target)
    ghost = target / "demo" / "modules" / "ghost.md"
    ghost.write_text("# ghost\n", encoding="utf-8")

    _code, payload = _invoke(repo, db, target, "--clean")

    assert not ghost.exists()
    assert payload["export"]["cleaned"]


def test_cli_incremental_skips_unchanged(
    repo_db: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, db = repo_db
    target = tmp_path / "wiki"
    _invoke(repo, db, target)
    chain = target / "demo" / "modules" / "chain.md"
    chain.write_text("<!-- keep -->\n", encoding="utf-8")
    monkeypatch.setattr(core, "_changed_files_since", lambda _state, _path: {"pkg/base.py"})

    _code, payload = _invoke(repo, db, target, "--incremental")

    assert "chain" in payload["export"]["skipped_modules"]
    assert "<!-- keep -->" in chain.read_text(encoding="utf-8")


def test_cli_refuses_repo_target_unless_allowed(
    repo_db: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, db = repo_db
    code = main(
        [
            "--repo-root",
            str(repo),
            "--db-path",
            str(db),
            "--target",
            str(repo),
            "--format",
            "json",
        ]
    )

    assert code == 2
    assert "allow_repo_target" in capsys.readouterr().err


def test_cli_exports_existing_db_when_indexer_fails(
    repo_db: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import skills.builtin.code_wiki.scripts.__main__ as cli_main

    def broken(*_args: object, **_kwargs: object):
        raise RuntimeError("indexer unavailable")

    monkeypatch.setattr(cli_main, "CodeIndexer", broken)
    repo, db = repo_db

    code, payload = _invoke(repo, db, tmp_path / "wiki")

    assert code == 0
    assert not payload["export"].get("fallback")
    assert "indexer unavailable" in payload["index"]["errors"][0]
