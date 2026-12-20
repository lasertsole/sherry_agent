"""Optional layers must degrade without taking the whole code_wiki export down."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.code_wiki.scripts import core  # noqa: E402

pytestmark = [pytest.mark.unit]


def _tiny_index_db(tmp_path: Path) -> Path:
    db = tmp_path / "index.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE symbols (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
            file_path TEXT NOT NULL, line_start INTEGER NOT NULL, language TEXT NOT NULL
        );
        INSERT INTO symbols(name, kind, file_path, line_start, language) VALUES
            ('api_main', 'function', 'api/main.py', 1, 'python'),
            ('api_util', 'function', 'api/util.py', 1, 'python'),
            ('api_core', 'function', 'api/core.py', 1, 'python'),
            ('web_app', 'function', 'web/app.py', 1, 'python'),
            ('web_view', 'function', 'web/view.py', 1, 'python'),
            ('web_router', 'function', 'web/router.py', 1, 'python');
        """
    )
    conn.commit()
    conn.close()
    return db


def test_export_falls_back_when_the_index_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "broken.db"
    db.write_text("not a sqlite database", encoding="utf-8")

    def broken(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(core, "_load_index", broken)

    result = core.export_wiki_from_index("demo", str(db))

    assert result["fallback"] is True
    assert result["reason"] == "index_unreadable"
    assert "file is not a database" in result["error"]


def test_export_uses_safe_defaults_for_invalid_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _tiny_index_db(tmp_path)
    monkeypatch.setitem(core.SKILLS_TOOLING, "code_wiki_export_max_symbols", "not-a-number")
    monkeypatch.setitem(core.SKILLS_TOOLING, "code_wiki_export_max_modules", 0)
    monkeypatch.setitem(core.SKILLS_TOOLING, "code_wiki_export_max_class_edges", None)
    monkeypatch.setattr(core, "get_wiki_path", lambda _tenant=None: tmp_path / "wiki")

    result = core.export_wiki_from_index("demo", str(db))

    assert result["fallback"] is False
    assert set(result["modules"]) == {"api", "web"}
    assert (tmp_path / "wiki" / "demo" / "README.md").is_file()


def test_export_skips_one_bad_module_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = _tiny_index_db(tmp_path)
    monkeypatch.setattr(core, "get_wiki_path", lambda _tenant=None: tmp_path / "wiki")
    original_write = core.write_doc

    def flaky_write(repo, filename, content, tenant=None, *, output_root=None):
        if filename.startswith("modules/") and filename.endswith("web.md"):
            raise OSError("read-only")
        return original_write(repo, filename, content, tenant, output_root=output_root)

    monkeypatch.setattr(core, "write_doc", flaky_write)

    result = core.export_wiki_from_index("demo", str(db))

    assert result["fallback"] is False
    assert result["degraded"] is True
    assert any("modules/web.md" in error for error in result["errors"])
    assert (tmp_path / "wiki" / "demo" / "modules" / "api.md").is_file()
    assert not (tmp_path / "wiki" / "demo" / "modules" / "web.md").exists()


def test_export_writes_a_placeholder_when_a_builder_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _tiny_index_db(tmp_path)
    monkeypatch.setattr(core, "get_wiki_path", lambda _tenant=None: tmp_path / "wiki")

    def broken_builder(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("diagram builder unavailable")

    monkeypatch.setattr(core, "_build_class_diagram", broken_builder)

    result = core.export_wiki_from_index("demo", str(db))

    assert result["fallback"] is False
    class_diagram = (tmp_path / "wiki" / "demo" / "diagrams" / "class-diagram.md").read_text(
        encoding="utf-8"
    )
    assert "could not be generated from the index" in class_diagram
    assert any("build diagrams/class-diagram.md" in error for error in result["errors"])


def test_export_records_an_auxiliary_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _tiny_index_db(tmp_path)
    monkeypatch.setattr(core, "get_wiki_path", lambda _tenant=None: tmp_path / "wiki")
    original_write = core.write_doc

    def flaky_write(repo, filename, content, tenant=None, *, output_root=None):
        if filename == "SCHEMA.md":
            raise OSError("disk full")
        return original_write(repo, filename, content, tenant, output_root=output_root)

    monkeypatch.setattr(core, "write_doc", flaky_write)

    result = core.export_wiki_from_index("demo", str(db))

    assert result["fallback"] is False
    assert result["degraded"] is True
    assert any("write SCHEMA.md" in error for error in result["errors"])
    assert (tmp_path / "wiki" / "demo" / "README.md").is_file()


def test_clean_stale_modules_reports_one_failed_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modules_dir = tmp_path / "wiki" / "demo" / "modules"
    (modules_dir / "Old").mkdir(parents=True)
    (modules_dir / "Old" / "README.md").write_text("# Old\n", encoding="utf-8")
    (modules_dir / "Gone.md").write_text("# Gone\n", encoding="utf-8")
    monkeypatch.setattr(core, "get_modules_dir", lambda *_args, **_kwargs: modules_dir)

    def broken_rmtree(_path: str) -> None:
        raise OSError("directory busy")

    monkeypatch.setattr(core.shutil, "rmtree", broken_rmtree)
    errors: list[str] = []

    removed = core._clean_stale_modules(
        "demo",
        {"Keep"},
        chapter_mode=True,
        tenant=None,
        output_root=None,
        errors=errors,
    )

    assert removed == ["modules/Gone.md"]
    assert any("clean Old" in error for error in errors)
