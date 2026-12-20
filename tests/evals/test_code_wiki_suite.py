"""Unit tests for the code-wiki eval suite."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from evals.code_wiki import suite
from evals.code_wiki.fixtures import GOLD_MODULES, GOLD_SYMBOLS, build_index_db
from evals.code_wiki.suite import (
    hub_generic_ratio,
    label_resolves,
    main,
    markdown_links,
    mermaid_nodes,
    run_eval,
    symbol_names,
)
from evals.shared.no_model import ModelCallBlockedError, no_model_calls

pytestmark = [pytest.mark.unit]


def test_no_model_guard_blocks_model_builders() -> None:
    with no_model_calls():
        from models import build_auxiliary_llm, try_build_embed_model

        assert try_build_embed_model() is None
        with pytest.raises(ModelCallBlockedError, match="build_auxiliary_llm"):
            build_auxiliary_llm()


def test_mermaid_nodes_parses_both_diagram_types() -> None:
    content = (
        '```mermaid\nflowchart TD\n  agent["agent"]\n'
        '  agent -->|5| tools["tools"]\n```\n'
        "```mermaid\nclassDiagram\n  class FileTool\n  %% path::FileTool\n```\n"
    )
    assert mermaid_nodes(content) == ["agent", "tools", "FileTool"]


def test_label_resolves_uses_tokens() -> None:
    valid = {"agent", "filetool"}
    assert label_resolves("agent", valid)
    assert label_resolves("agent/core.py::FileTool", valid)
    assert not label_resolves("unknown_symbol", valid)


def test_markdown_links_skips_external_and_anchors() -> None:
    content = "[a](modules/agent.md) [b](#top) [c](https://example.com) ![img](x.png)"
    assert markdown_links(content) == ["modules/agent.md"]


def test_fixture_db_has_gold_symbols_and_generic_hub(tmp_path: Path) -> None:
    db = build_index_db(tmp_path / "index" / "codeintel" / "symbols.db")
    names = symbol_names(db)
    assert set(GOLD_SYMBOLS).issubset(set(names))
    ratio, hubs = hub_generic_ratio(db)
    assert 0.0 < ratio <= 1.0
    assert "run" in hubs


def test_run_eval_produces_planned_metrics(tmp_path: Path) -> None:
    db = build_index_db(tmp_path / "index" / "codeintel" / "symbols.db")
    result = run_eval(db, tmp_path / "export", GOLD_MODULES, GOLD_SYMBOLS)
    metrics = result["metrics"]
    assert set(metrics) == {
        "symbol_coverage_pct",
        "effective_coverage_pct",
        "export_symbol_cap",
        "gold_symbols_total",
        "exported_symbols",
        "module_completeness",
        "graph_accuracy",
        "link_validity",
        "hub_generic_ratio",
    }
    assert metrics["symbol_coverage_pct"] == 50.0
    assert metrics["effective_coverage_pct"] == 100.0
    assert metrics["export_symbol_cap"] == 12
    assert metrics["gold_symbols_total"] == len(GOLD_SYMBOLS)
    assert metrics["exported_symbols"] == 12
    assert metrics["module_completeness"] == 1.0
    assert metrics["graph_accuracy"] == 1.0
    assert metrics["link_validity"] == 1.0
    assert 0.0 < metrics["hub_generic_ratio"] <= 1.0
    assert result["cases"]
    assert all("check" in case for case in result["cases"])


def test_main_writes_report_and_prints_aggregate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = main(argv=[], results_dir=tmp_path)
    report_path = tmp_path / "eval_report.json"
    assert report_path.is_file()
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert set(payload) >= {"metrics", "cases", "aggregate"}
    assert "code_wiki aggregate" in capsys.readouterr().out
    assert report["aggregate"]["symbol_coverage_pct"] == 50.0
    assert report["aggregate"]["effective_coverage_pct"] == 100.0
    assert report["aggregate"]["link_validity"] == 1.0


def test_main_missing_dataset_loudly_skips(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv=["--dataset", str(tmp_path / "missing.db")], results_dir=tmp_path)
    assert exc.value.code == 3
    assert not (tmp_path / "eval_report.json").exists()


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _make_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "eval@example.com")
    _git(repo, "config", "user.name", "Eval")
    (repo / "alpha.py").write_text(
        "class Alpha:\n    pass\n\n\ndef alpha_run():\n    return Alpha()\n",
        encoding="utf-8",
    )
    (repo / "beta.py").write_text(
        "class Beta:\n    pass\n\n\ndef beta_run():\n    return Beta()\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Fixture\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "fixture")
    return _git(repo, "rev-parse", "HEAD")


def test_load_dataset_builds_and_caches_external_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(suite, "_EXTERNAL_CACHE_ROOT", tmp_path / "cache")
    repo = tmp_path / "source"
    sha = _make_git_repo(repo)
    dataset = tmp_path / "dataset.json"
    dataset.write_text(
        json.dumps(
            {
                "name": "fixture",
                "source": {"url": str(repo), "ref": sha},
                "gold_modules": ["alpha"],
                "gold_symbols": ["Alpha", "Beta"],
            }
        ),
        encoding="utf-8",
    )

    db_path, modules, symbols = suite.load_dataset(dataset)
    assert db_path.is_file()
    assert modules == ("alpha",)
    assert symbols == ("Alpha", "Beta")

    repo_dir = db_path.parent / "repo"
    repo_dir.rename(db_path.parent / "repo-moved")
    cached, _, _ = suite.load_dataset(dataset)
    assert cached == db_path
    assert not repo_dir.exists()


def test_load_dataset_requires_db_path_or_source(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset.json"
    dataset.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="db_path or source"):
        suite.load_dataset(dataset)
