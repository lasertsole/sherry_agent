"""L15: LLM contradiction pass writes idempotent frontmatter."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import contradictions  # noqa: E402

pytestmark = [pytest.mark.unit]


class FakeLLM:
    """Minimal async LLM stub returning a fixed JSON payload."""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls = 0

    async def ainvoke(self, messages: list[object]) -> object:
        self.calls += 1
        assert messages
        return SimpleNamespace(content=json.dumps(self.payload, ensure_ascii=False))


def _write_page(root: Path, name: str, topic: str, claim: str) -> None:
    path = root / "concepts" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    frontmatter = {"title": name, "topic": topic, "type": "concept", "tags": ["concept"]}
    path.write_text(
        f"---\n{yaml.safe_dump(frontmatter, sort_keys=False)}---\n\n# {name}\n\n- {claim}\n",
        encoding="utf-8",
    )


def _frontmatter(path: Path) -> dict:
    content = path.read_text(encoding="utf-8")
    return yaml.safe_load(content.split("---", 2)[1]) or {}


def test_detect_records_contradictions_on_both_pages(tmp_path: Path) -> None:
    _write_page(tmp_path, "alpha", "policy", "The service is available in region A.")
    _write_page(tmp_path, "beta", "policy", "The service is unavailable in region A.")
    llm = FakeLLM(
        {
            "contradictions": [
                {
                    "file": "concepts/alpha.md",
                    "target": "concepts/beta.md",
                    "claim": "The service is available in region A.",
                    "reason": "Opposite availability claims.",
                }
            ]
        }
    )

    report = contradictions.detect_contradictions(wiki_root=tmp_path, llm=llm)

    assert report["groups"] == 1
    assert report["pages"] == 2
    assert len(report["findings"]) == 1
    assert set(report["updated"]) == {"concepts/alpha.md", "concepts/beta.md"}
    alpha = _frontmatter(tmp_path / "concepts" / "alpha.md")
    beta = _frontmatter(tmp_path / "concepts" / "beta.md")
    assert alpha["contradictions"] == ["concepts/beta.md"]
    assert beta["contradictions"] == ["concepts/alpha.md"]
    assert alpha["contradiction_notes"][0]["reason"] == "Opposite availability claims."

    second = contradictions.detect_contradictions(wiki_root=tmp_path, llm=llm)
    assert second["updated"] == []
    assert _frontmatter(tmp_path / "concepts" / "alpha.md")["contradictions"] == [
        "concepts/beta.md"
    ]


def test_dry_run_does_not_write(tmp_path: Path) -> None:
    _write_page(tmp_path, "alpha", "policy", "The service is available in region A.")
    _write_page(tmp_path, "beta", "policy", "The service is unavailable in region A.")
    llm = FakeLLM(
        {
            "contradictions": [
                {
                    "file": "concepts/alpha.md",
                    "target": "concepts/beta.md",
                    "claim": "conflict",
                    "reason": "conflict",
                }
            ]
        }
    )
    report = contradictions.detect_contradictions(wiki_root=tmp_path, llm=llm, dry_run=True)
    assert report["findings"]
    assert report["updated"] == []
    assert "contradictions" not in _frontmatter(tmp_path / "concepts" / "alpha.md")


def test_unknown_files_and_llm_failure_are_fail_open(tmp_path: Path) -> None:
    _write_page(tmp_path, "alpha", "policy", "The service is available in region A.")
    _write_page(tmp_path, "beta", "policy", "The service is unavailable in region A.")
    llm = FakeLLM(
        {
            "contradictions": [
                {"file": "concepts/alpha.md", "target": "concepts/missing.md", "claim": "x"}
            ]
        }
    )
    report = contradictions.detect_contradictions(wiki_root=tmp_path, llm=llm)
    assert report["findings"] == []
    assert report["updated"] == []
    assert llm.calls == 1
