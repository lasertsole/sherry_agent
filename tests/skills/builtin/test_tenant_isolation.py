"""Three knowledge bases resolve tenant-scoped roots without breaking default."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.code_wiki.scripts import core as code_core  # noqa: E402
from skills.builtin.llm_wiki.scripts import core as llm_core  # noqa: E402

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _legacy_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SHERRY_TENANT", raising=False)
    monkeypatch.setattr(llm_core, "APP_HOME", tmp_path / "app")
    monkeypatch.setattr(code_core, "APP_HOME", tmp_path / "app")
    yield


def test_llm_wiki_tenant_paths():
    base = (llm_core.APP_HOME / "wikis" / "llm-wiki").resolve()
    assert llm_core.get_wiki_path() == base
    assert llm_core.get_wiki_path("acme") == (base / "acme").resolve()
    assert llm_core.get_wiki_path("beta") == (base / "beta").resolve()


def test_code_wiki_tenant_paths():
    base = (code_core.APP_HOME / "wikis" / "code-wiki").resolve()
    assert code_core.get_wiki_path() == base
    assert code_core.get_repo_wiki_path("repo") == (base / "repo").resolve()
    assert code_core.get_repo_wiki_path("repo", "acme") == (base / "acme" / "repo").resolve()


def test_invalid_tenant_is_rejected_by_skill_paths():
    with pytest.raises(ValueError):
        llm_core.get_wiki_path("../acme")
    with pytest.raises(ValueError):
        code_core.get_repo_wiki_path("repo", "../acme")
