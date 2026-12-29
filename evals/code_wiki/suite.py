"""code-wiki evaluation suite — deterministic export quality metrics.

Builds a minimal code_intel SQLite index, runs the real
``export_wiki_from_index`` into a temp directory, then scores the exported
Markdown: capped symbol coverage plus cap-adjusted effective coverage,
module completeness, Mermaid graph accuracy, relative-link validity and the
share of generic names in the top-10 hubs. No agent and no LLM are used.

Metrics mirror plan section 4. Results land in
evals/results/code_wiki/<run_id>/.

Usage:
    uv run python evals/evals.py code_wiki
    uv run python evals/evals.py code_wiki --dataset /path/to/index.db
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config.features import SKILLS_TOOLING  # noqa: E402
from evals.code_wiki.fixtures import (  # noqa: E402
    GOLD_MODULES,
    GOLD_SYMBOLS,
    build_index_db,
    top_dirs,
)
from evals.shared.no_model import no_model_calls  # noqa: E402
from skills.builtin.code_wiki.scripts import core as code_core  # noqa: E402

_FENCE_RE = re.compile(r"^```mermaid\s*\n(.*?)^```", re.MULTILINE | re.DOTALL)
_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE)
_NODE_RE = re.compile(r'[A-Za-z_][\w-]*\s*\[\s*"?(.*?)"?\s*\]')
_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)\)")
_EXTERNAL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:|^//|^#|^mailto:")
_DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")
_EXTERNAL_CACHE_ROOT = REPO_ROOT / "evals" / "results" / "_cache" / "code_wiki"
_GIT_TIMEOUT_S = 600


def _git(args: list[str], *, cwd: Path | None = None) -> str:
    """Run a git command and return stdout, raising on failure."""
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"git {' '.join(args)} failed: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail or completed.returncode}")
    return completed.stdout.strip()


def _safe_cache_key(value: str, fallback: str) -> str:
    """Turn an untrusted dataset value into a safe single path component."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    return cleaned[:80] or fallback


def _source_url(raw: str, dataset_path: Path) -> str:
    """Resolve a source URL, accepting absolute paths for local fixtures."""
    url = raw.strip()
    if not url:
        raise ValueError("code_wiki dataset source needs url")
    if "://" in url or url.startswith("git@"):
        return url
    candidate = Path(url).expanduser()
    if not candidate.is_absolute():
        candidate = dataset_path.parent / candidate
    if not candidate.exists():
        raise ValueError(f"code_wiki dataset source path does not exist: {candidate}")
    return str(candidate.resolve())


def _prepare_external_index(name: str, source: dict[str, Any], dataset_path: Path) -> Path:
    """Clone a pinned external repo and build a cached code_intel index."""
    from agent.tools.code_intel import CodeIndexer
    from config.features.agent_side import CODE_INTEL

    url = _source_url(str(source.get("url") or ""), dataset_path)
    ref = str(source.get("ref") or "").strip()
    if not ref:
        raise ValueError("code_wiki dataset source needs ref")

    key = f"{_safe_cache_key(name, 'dataset')}-{_safe_cache_key(ref, 'ref')}"
    cache_dir = _EXTERNAL_CACHE_ROOT / key
    db_path = cache_dir / "index.db"
    if db_path.is_file():
        return db_path

    repo_dir = cache_dir / "repo"
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    try:
        with no_model_calls():
            _git(["clone", "--quiet", url, str(repo_dir)])
            _git(["-C", str(repo_dir), "checkout", "--quiet", ref])
            CodeIndexer(db_path, CODE_INTEL).index_directory(repo_dir, force=True)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        shutil.rmtree(repo_dir, ignore_errors=True)
        db_path.unlink(missing_ok=True)
        raise ValueError(f"cannot prepare code_wiki external source {name!r}: {exc}") from exc
    if not db_path.is_file():
        raise ValueError(f"code_wiki external source {name!r} did not produce an index")
    return db_path


def mermaid_nodes(content: str) -> list[str]:
    """Extract classDiagram classes and flowchart node labels from Mermaid blocks."""
    labels: list[str] = []
    for block in _FENCE_RE.findall(content or ""):
        diagram = next((line.strip().lower() for line in block.splitlines() if line.strip()), "")
        if diagram.startswith("classdiagram"):
            labels.extend(match.group(1) for match in _CLASS_RE.finditer(block))
        elif diagram.startswith(("flowchart", "graph")):
            labels.extend(match.group(1).strip() for match in _NODE_RE.finditer(block))
    return [label for label in labels if label]


def label_resolves(label: str, valid: set[str]) -> bool:
    """Return True when a Mermaid label shares a token with a known symbol/module."""
    tokens = [token for token in re.split(r"[^A-Za-z0-9_]+", label.lower()) if token]
    return any(token in valid for token in tokens)


def markdown_links(content: str) -> list[str]:
    """Return relative Markdown link targets (external/anchor links excluded)."""
    targets: list[str] = []
    for _text, target in _LINK_RE.findall(content or ""):
        if target and not _EXTERNAL_RE.match(target):
            targets.append(target)
    return targets


def symbol_names(db_path: Path) -> list[str]:
    """Read indexed symbol names from an SQLite index."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute("SELECT name FROM symbols WHERE name IS NOT NULL").fetchall()
    finally:
        conn.close()
    return [str(row[0]) for row in rows]


def hub_generic_ratio(db_path: Path, top_n: int = 10) -> tuple[float, list[str]]:
    """Share of generic names among the top-N symbols by raw edge degree."""
    conn = sqlite3.connect(str(db_path))
    try:
        names = {int(row[0]): str(row[1]) for row in conn.execute("SELECT id, name FROM symbols")}
        degree: Counter[int] = Counter()
        for table, src, dst in (
            ("call_edges", "caller_id", "callee_id"),
            ("import_edges", "importer_id", "imported_id"),
            ("inherit_edges", "child_id", "parent_id"),
            ("mixin_edges", "host_id", "mixin_id"),
        ):
            try:
                rows = conn.execute(f"SELECT {src}, {dst} FROM {table}").fetchall()  # noqa: S608
            except sqlite3.OperationalError:
                continue
            for left, right in rows:
                if left in names:
                    degree[int(left)] += 1
                if right in names:
                    degree[int(right)] += 1
    finally:
        conn.close()
    ranked = sorted(names, key=lambda sid: (-degree[sid], names[sid]))[:top_n]
    generic = {str(item).lower() for item in SKILLS_TOOLING["code_wiki_generic_symbol_names"]}
    polluted = [names[sid] for sid in ranked if names[sid].lower() in generic]
    ratio = len(polluted) / len(ranked) if ranked else 0.0
    return ratio, polluted


def score_modules(wiki_dir: Path, gold_modules: tuple[str, ...]) -> tuple[float, list[dict]]:
    """Check that every gold subsystem has a generated module page."""
    modules_dir = wiki_dir / "modules"
    present = {path.stem for path in modules_dir.glob("*.md")} if modules_dir.is_dir() else set()
    cases = [{"module": name, "present": name in present} for name in gold_modules]
    hits = sum(1 for case in cases if case["present"])
    return (hits / len(cases) if cases else 0.0), cases


def score_graph(wiki_dir: Path, valid: set[str]) -> tuple[float, list[dict]]:
    """Resolve every Mermaid node against indexed symbols and documented modules."""
    pages = [wiki_dir / "architecture.md", wiki_dir / "diagrams" / "class-diagram.md"]
    cases: list[dict] = []
    for page in pages:
        if not page.is_file():
            continue
        for label in mermaid_nodes(page.read_text(encoding="utf-8")):
            cases.append(
                {
                    "page": page.relative_to(wiki_dir).as_posix(),
                    "node": label,
                    "resolved": label_resolves(label, valid),
                }
            )
    hits = sum(1 for case in cases if case["resolved"])
    return (hits / len(cases) if cases else 0.0), cases


def score_links(wiki_dir: Path) -> tuple[float, list[dict]]:
    """Verify every relative Markdown link resolves to a file in the export."""
    cases: list[dict] = []
    for page in sorted(wiki_dir.rglob("*.md")):
        content = page.read_text(encoding="utf-8")
        rel = page.relative_to(wiki_dir).as_posix()
        for target in markdown_links(content):
            resolved = (page.parent / target).resolve()
            cases.append(
                {
                    "page": rel,
                    "target": target,
                    "resolved": resolved.is_file(),
                }
            )
        for match in re.finditer(r"\[\[([^\]]+)\]\]", content):
            cases.append(
                {"page": rel, "target": match.group(1), "resolved": False, "kind": "wikilink"}
            )
    hits = sum(1 for case in cases if case["resolved"])
    return (hits / len(cases) if cases else 0.0), cases


def run_eval(
    db_path: Path,
    out_dir: Path,
    gold_modules: tuple[str, ...] = GOLD_MODULES,
    gold_symbols: tuple[str, ...] = GOLD_SYMBOLS,
    *,
    max_symbols: int = 12,
) -> dict[str, Any]:
    """Export the index with all model builders trapped off."""
    with no_model_calls():
        return _run_eval_impl(
            db_path,
            out_dir,
            gold_modules,
            gold_symbols,
            max_symbols=max_symbols,
        )


def write_report(out_dir: Path, report: dict[str, Any]) -> Path:
    """Persist the JSON report and return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "eval_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _run_eval_impl(
    db_path: Path,
    out_dir: Path,
    gold_modules: tuple[str, ...] = GOLD_MODULES,
    gold_symbols: tuple[str, ...] = GOLD_SYMBOLS,
    *,
    max_symbols: int = 12,
) -> dict[str, Any]:
    """Export the index and score all five code-wiki metrics."""
    previous_cap = SKILLS_TOOLING["code_wiki_export_max_symbols"]
    SKILLS_TOOLING["code_wiki_export_max_symbols"] = max_symbols
    try:
        export = code_core.export_wiki_from_index(
            "evalrepo",
            str(db_path),
            output_root=out_dir,
            link_style="markdown",
            chapter_mode=False,
        )
    finally:
        SKILLS_TOOLING["code_wiki_export_max_symbols"] = previous_cap
    if export.get("fallback"):
        raise RuntimeError(f"export_wiki_from_index fell back: {export}")

    wiki_dir = out_dir / "evalrepo"
    state = json.loads((wiki_dir / ".codewiki-state.json").read_text(encoding="utf-8"))
    total = int(state.get("total_symbols") or 0)
    exported = int(state.get("symbols") or 0)
    coverage_pct = 100.0 * exported / total if total else 0.0
    coverage_base = min(total, max_symbols, len(gold_symbols)) if total else 0
    effective_coverage_pct = 100.0 * exported / coverage_base if coverage_base else 0.0

    module_completeness, module_cases = score_modules(wiki_dir, gold_modules)
    names = set(symbol_names(db_path))
    names.update(gold_symbols)
    names.update(str(module) for module in state.get("modules_documented") or [])
    graph_accuracy, graph_cases = score_graph(wiki_dir, {name.lower() for name in names})
    link_validity, link_cases = score_links(wiki_dir)
    generic_ratio, generic_hubs = hub_generic_ratio(db_path)

    metrics: dict[str, Any] = {
        "symbol_coverage_pct": coverage_pct,
        "effective_coverage_pct": effective_coverage_pct,
        "export_symbol_cap": max_symbols,
        "gold_symbols_total": len(gold_symbols),
        "exported_symbols": exported,
        "module_completeness": module_completeness,
        "graph_accuracy": graph_accuracy,
        "link_validity": link_validity,
        "hub_generic_ratio": generic_ratio,
    }
    cases = (
        [{"check": "module", **case} for case in module_cases]
        + [{"check": "graph", **case} for case in graph_cases]
        + [{"check": "link", **case} for case in link_cases]
    )
    return {
        "metrics": metrics,
        "cases": cases,
        "details": {
            "db_path": str(db_path),
            "export": {key: export.get(key) for key in ("symbols", "total_symbols", "modules")},
            "generic_top_hubs": generic_hubs,
            "wiki_dir": str(wiki_dir),
        },
    }


def load_dataset(path: Path) -> tuple[Path, tuple[str, ...], tuple[str, ...]]:
    """Resolve a --dataset path to (db_path, gold_modules, gold_symbols)."""
    if path.suffix.lower() in _DB_SUFFIXES:
        db_path = path
        return db_path, top_dirs(db_path), tuple(symbol_names(db_path))
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("code_wiki dataset must be a JSON object or an SQLite index")

    raw_db = str(payload.get("db_path") or "").strip()
    source = payload.get("source")
    if raw_db:
        db_path = Path(raw_db).expanduser()
        if not db_path.is_absolute():
            db_path = path.parent / db_path
    elif isinstance(source, dict):
        name = str(payload.get("name") or source.get("name") or path.stem)
        db_path = _prepare_external_index(name, source, path)
    else:
        raise ValueError("code_wiki dataset needs db_path or source.url/ref")

    modules = tuple(str(item) for item in payload.get("gold_modules") or []) or top_dirs(db_path)
    symbols = tuple(str(item) for item in payload.get("gold_symbols") or []) or tuple(
        symbol_names(db_path)
    )
    return db_path, modules, symbols


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict[str, Any]:
    """CLI entry point: export a synthetic index and write the code-wiki report."""
    parser = argparse.ArgumentParser(description="code-wiki evaluation suite")
    parser.add_argument("--dataset", default=None, help="optional SQLite index or JSON descriptor")
    args, _unknown = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(results_dir)
        if results_dir is not None
        else REPO_ROOT / "evals" / "results" / "code_wiki" / run_id
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    dataset_label = "built-in synthetic index"
    if args.dataset:
        dataset_path = Path(args.dataset).expanduser()
        if not dataset_path.is_file():
            print(  # noqa: T201
                f"[evals] code_wiki SKIPPED: dataset {dataset_path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        try:
            db_path, modules, symbols = load_dataset(dataset_path)
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(f"[evals] HARNESS FAILURE: {exc}", flush=True)  # noqa: T201
            raise SystemExit(2) from exc
        if not db_path.is_file():
            print(  # noqa: T201
                f"[evals] code_wiki SKIPPED: index {db_path} from dataset is missing.",
                flush=True,
            )
            raise SystemExit(3)
        dataset_label = str(dataset_path)
    else:
        db_path = build_index_db(out_dir / "index" / "codeintel" / "symbols.db")
        modules, symbols = GOLD_MODULES, GOLD_SYMBOLS

    started = time.monotonic()
    result = run_eval(db_path, out_dir / "export", modules, symbols)
    aggregate: dict[str, Any] = {
        **result["metrics"],
        "cases_total": len(result["cases"]),
        "duration_s": round(time.monotonic() - started, 2),
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "suite": "code_wiki",
        "dataset": dataset_label,
        "metrics": result["metrics"],
        "cases": result["cases"],
        "details": result["details"],
        "aggregate": aggregate,
    }
    report_path = write_report(out_dir, report)
    print(f"[evals] code_wiki aggregate: {aggregate}", flush=True)  # noqa: T201
    print(f"[evals] report: {report_path}", flush=True)  # noqa: T201
    return report


if __name__ == "__main__":
    main()
