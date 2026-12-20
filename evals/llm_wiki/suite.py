"""llm-wiki evaluation suite — retrieval, lint and incremental-ingest metrics.

Runs the *real* llm-wiki skill scripts (``init_wiki``, ``save_source``,
``save_binary_source``, ``ensure_entity_stubs``, ``search_wiki``, ``lint_wiki``,
``export_wiki``) against a synthetic corpus in a temporary wiki root. No LLM is
called: the binary semantic pass is replaced with a deterministic stub, and the
extractive ``Answer:`` lines are graded with token-level EM/F1.

Metrics mirror plan section 3: page_recall@k, entity_recall, answer_em/f1,
lint_findings (orphan/broken_link/contradiction/tag_audit), and
incremental_hit_rate. Results land in evals/results/llm_wiki/<run_id>/.

Usage:
    uv run python evals/evals.py llm_wiki
    uv run python evals/evals.py llm_wiki --dataset /path/to/corpus.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config.features import SKILLS_TOOLING  # noqa: E402
from evals.graph_rag.answer_correctness import em, f1  # noqa: E402
from evals.llm_wiki.fixtures import (  # noqa: E402
    LINT_TAGS,
    QA_CASES,
    ROGUE_TAG,
    SOURCES,
    Entity,
    QACase,
    SourceDoc,
    load_dataset,
)
from evals.shared.no_model import no_model_calls  # noqa: E402
from skills.builtin.llm_wiki.scripts import core as wiki_core  # noqa: E402
from skills.builtin.llm_wiki.scripts import entities as wiki_entities  # noqa: E402
from skills.builtin.llm_wiki.scripts import export as wiki_export  # noqa: E402
from skills.builtin.llm_wiki.scripts import ingest as wiki_ingest  # noqa: E402
from skills.builtin.llm_wiki.scripts import search as wiki_search  # noqa: E402

TOP_KS = (1, 3, 5)
_ANSWER_RE = re.compile(r"^Answer:\s*(.+?)\s*$", re.MULTILINE)


@contextmanager
def wiki_root(root: Path) -> Iterator[Path]:
    """Point the wiki scripts at *root* for the duration of the block."""
    root.mkdir(parents=True, exist_ok=True)
    previous_env = os.environ.get("SHERRY_WIKI_DIR")
    previous_home = str(SKILLS_TOOLING.get("llm_wiki_home") or "")
    os.environ["SHERRY_WIKI_DIR"] = str(root)
    SKILLS_TOOLING["llm_wiki_home"] = ""
    try:
        yield root
    finally:
        if previous_env is None:
            os.environ.pop("SHERRY_WIKI_DIR", None)
        else:
            os.environ["SHERRY_WIKI_DIR"] = previous_env
        SKILLS_TOOLING["llm_wiki_home"] = previous_home


def recall_at_k(retrieved: list[str], gold: tuple[str, ...], k: int) -> float:
    """Fraction of gold page stems present in the top-k retrieval results."""
    gold_set = set(gold)
    if not gold_set or k <= 0:
        return 0.0
    return len(set(retrieved[:k]) & gold_set) / len(gold_set)


def extract_answer(content: str) -> str:
    """Return the first deterministic ``Answer:`` value in a page body."""
    match = _ANSWER_RE.search(content or "")
    return match.group(1).strip() if match else ""


def lint_findings(report: dict[str, Any]) -> dict[str, int]:
    """Split the lint report into the four plan-level finding buckets."""

    def count(key: str) -> int:
        value = report.get(key)
        return len(value) if isinstance(value, list) else 0

    return {
        "orphan": count("orphan_pages"),
        "broken_link": count("broken_links"),
        "contradiction": count("contradictions"),
        "tag_audit": count("tag_audit"),
    }


def _write_taxonomy(root: Path, source_tags: tuple[str, ...] = ()) -> None:
    """Seed SCHEMA.md with a tag taxonomy so tag_audit has a reference set."""
    taxonomy = sorted(set(LINT_TAGS) | set(source_tags))
    tags = "\n".join(f"- {tag}" for tag in taxonomy)
    (root / "SCHEMA.md").write_text(
        "# Wiki Schema\n\n## Tag Taxonomy\n\n" + tags + "\n", encoding="utf-8"
    )


def _write_lint_pages(root: Path) -> None:
    """Write two concept pages that trigger contradiction/tag/broken-link findings."""
    concepts = root / "concepts"
    concepts.mkdir(parents=True, exist_ok=True)
    alpha = (
        "---\n"
        "title: Concept Alpha\n"
        "created: 2026-01-01\n"
        "updated: 2026-01-01\n"
        "type: concept\n"
        f"tags: [concept, {ROGUE_TAG}]\n"
        "contradictions: [concept-beta]\n"
        "---\n\n"
        "# Concept Alpha\n\n"
        "Alpha cross-references [[concept-beta]] and [[SCHEMA]].\n"
    )
    beta = (
        "---\n"
        "title: Concept Beta\n"
        "created: 2026-01-01\n"
        "updated: 2026-01-01\n"
        "type: concept\n"
        "tags: [concept]\n"
        "---\n\n"
        "# Concept Beta\n\n"
        "Beta references [[concept-alpha]] and the deliberately missing [[MissingPage]].\n"
    )
    (concepts / "concept-alpha.md").write_text(alpha, encoding="utf-8")
    (concepts / "concept-beta.md").write_text(beta, encoding="utf-8")


def _ingest_binary(root: Path) -> dict[str, Any]:
    """Run save_binary_source with a deterministic (no-LLM) semantic stub."""
    original = getattr(wiki_ingest, "_semantics_async")

    async def _fake_semantics(text: str) -> str:
        del text
        return json.dumps(
            {
                "entities": [{"name": "Binary Entity", "type": "concept"}],
                "relations": [],
            }
        )

    setattr(wiki_ingest, "_semantics_async", _fake_semantics)
    try:
        payload = (
            b"# Binary notes\n\n"
            b"The binary-source path is exercised without an LLM.\n\n"
            b"Answer: Binary notes ingested deterministically\n"
        )
        result = wiki_ingest.save_binary_source(
            content_bytes=payload,
            content_type="text",
            filename="bin-notes.md",
            wiki_root=root,
        )
    finally:
        setattr(wiki_ingest, "_semantics_async", original)
    if not result.get("success"):
        raise RuntimeError(f"save_binary_source failed: {result}")
    return result


def _emit_sources(root: Path, sources: tuple[SourceDoc, ...]) -> list[str]:
    """Save every fixture source through the real ingest function."""
    paths: list[str] = []
    for source in sources:
        saved = wiki_ingest.save_source(
            content=source.content,
            category=source.category,
            filename=f"{source.name}.md",
        )
        if not saved.get("success"):
            raise RuntimeError(f"save_source failed for {source.name}: {saved}")
        paths.append(str(saved["file_path"]))
    return paths


def _score_qa(
    root: Path, qa_cases: tuple[QACase, ...]
) -> tuple[list[dict], dict[str, float], dict]:
    """Search the wiki for each probe and score recall plus extractive EM/F1."""
    cases: list[dict] = []
    recall_totals = {k: 0.0 for k in TOP_KS}
    em_total = 0.0
    f1_total = 0.0
    for case in qa_cases:
        results = wiki_search.search_wiki(case.keyword, limit=10)
        retrieved = [Path(str(item["file"])).stem for item in results]
        predicted = ""
        for item in results:
            path = root / str(item["file"])
            if path.is_file():
                found = extract_answer(path.read_text(encoding="utf-8"))
                if found:
                    predicted = found
                    break
        case_em = em(predicted, case.gold_answer)
        case_f1 = f1(predicted, case.gold_answer)
        case_recall = {k: recall_at_k(retrieved, case.gold_pages, k) for k in TOP_KS}
        for k in TOP_KS:
            recall_totals[k] += case_recall[k]
        em_total += case_em
        f1_total += case_f1
        cases.append(
            {
                "question": case.question,
                "keyword": case.keyword,
                "gold_pages": list(case.gold_pages),
                "retrieved": retrieved,
                "predicted_answer": predicted,
                "gold_answer": case.gold_answer,
                "answer_em": case_em,
                "answer_f1": case_f1,
                **{f"page_recall@{k}": case_recall[k] for k in TOP_KS},
            }
        )
    count = len(qa_cases) or 1
    metrics = {
        **{f"page_recall@{k}": recall_totals[k] / count for k in TOP_KS},
        "answer_em": em_total / count,
        "answer_f1": f1_total / count,
    }
    return cases, metrics, {"results_total": len(qa_cases)}


def _score_entities(root: Path, entities: tuple[Entity, ...]) -> tuple[float, dict[str, Any]]:
    """Measure the gold entities that have a generated entity stub page."""
    expected = [wiki_entities._safe_slug(name) for name, _kind in entities]
    entities_dir = root / "entities"
    present = {path.stem.lower() for path in entities_dir.glob("*.md")}
    hits = sum(1 for slug in expected if slug.lower() in present)
    detail = {"expected": expected, "present": sorted(present), "hits": hits}
    return (hits / len(expected) if expected else 0.0), detail


def _score_incremental(root: Path, first: SourceDoc) -> tuple[float, dict[str, Any]]:
    """Re-ingest a duplicate plus a new source and check dedup/index updates."""
    duplicate = wiki_ingest.save_source(
        content=first.content,
        category=first.category,
        filename=f"{first.name}.md",
    )
    delta = SourceDoc(
        name="art-delta",
        category="articles",
        title="Delta signal",
        keyword="delta-signal",
        summary="Delta signal is a late-arriving source.",
        facts="Delta signal increased throughput by 5 percent.",
        answer="Delta signal increased throughput by 5 percent",
        entities=(("Delta Signal", "concept"),),
    )
    added = wiki_ingest.save_source(
        content=delta.content,
        category=delta.category,
        filename=f"{delta.name}.md",
    )
    index_text = (root / "index.md").read_text(encoding="utf-8")
    cases = [
        {
            "case": "duplicate_deduped",
            "expected": True,
            "observed": bool(duplicate.get("deduped")),
        },
        {
            "case": "new_source_indexed",
            "expected": True,
            "observed": bool(added.get("success")) and f"[[{delta.name}]]" in index_text,
        },
    ]
    hits = sum(1 for case in cases if case["expected"] == case["observed"])
    return hits / len(cases), {"cases": cases, "new_source": delta.name}


def _run_eval_impl(
    root: Path,
    sources: tuple[SourceDoc, ...],
    qa_cases: tuple[QACase, ...],
) -> dict[str, Any]:
    """Run the full llm-wiki eval under the real skill scripts at *root*."""
    entities = tuple(entity for source in sources for entity in source.entities)
    source_tags = tuple(tag for source in sources for tag in source.tags)
    with wiki_root(root):
        init = wiki_core.init_wiki()
        if init.get("errors"):
            raise RuntimeError(f"init_wiki failed: {init['errors']}")
        _write_taxonomy(root, source_tags)
        saved_paths = _emit_sources(root, sources)
        stubbed = wiki_entities.ensure_entity_stubs(
            [{"name": name, "type": kind} for name, kind in entities],
            wiki_root=root,
            source="index",
        )
        _write_lint_pages(root)
        binary = _ingest_binary(root)
        export = wiki_export.export_wiki(
            wiki_root=root,
            target=root.parent / "llm-wiki-export",
            mode="github",
        )
        if not export.get("success"):
            raise RuntimeError(f"export_wiki failed: {export}")
        cases, qa_metrics, search_detail = _score_qa(root, qa_cases)
        entity_recall, entity_detail = _score_entities(root, entities)
        incremental_hit_rate, incremental_detail = _score_incremental(root, sources[0])
        lint_report = wiki_search.lint_wiki()
        if not isinstance(lint_report, dict):
            raise RuntimeError("lint_wiki did not return a dict report")
        findings = lint_findings(lint_report)

    metrics: dict[str, Any] = {
        **qa_metrics,
        "entity_recall": entity_recall,
        "lint_findings": findings,
        "incremental_hit_rate": incremental_hit_rate,
    }
    return {
        "metrics": metrics,
        "cases": cases,
        "details": {
            "saved_sources": saved_paths,
            "entity_stubs": stubbed,
            "entity_recall": entity_detail,
            "binary": {
                "file_path": binary.get("file_path"),
                "entity_stubs": binary.get("entity_stubs"),
            },
            "export": {
                "target": export.get("target"),
                "pages": export.get("pages"),
            },
            "search": search_detail,
            "incremental": incremental_detail,
            "lint_details": {
                "orphan_pages": lint_report.get("orphan_pages", []),
                "broken_links": lint_report.get("broken_links", []),
                "contradictions": lint_report.get("contradictions", []),
                "tag_audit": lint_report.get("tag_audit", []),
            },
        },
    }


def run_eval(
    root: Path,
    sources: tuple[SourceDoc, ...],
    qa_cases: tuple[QACase, ...],
) -> dict[str, Any]:
    """Run the suite with all model builders trapped off."""
    with no_model_calls():
        return _run_eval_impl(root, sources, qa_cases)


def write_report(out_dir: Path, report: dict[str, Any]) -> Path:
    """Persist the JSON report and return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "eval_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict[str, Any]:
    """CLI entry point: run the suite and write evals/results/llm_wiki/<id>/."""
    parser = argparse.ArgumentParser(description="llm-wiki evaluation suite")
    parser.add_argument("--dataset", default=None, help="optional JSON/JSONL corpus override")
    args, _unknown = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    sources, qa_cases = SOURCES, QA_CASES
    dataset_label = "built-in synthetic corpus"
    if args.dataset:
        path = Path(args.dataset).expanduser()
        if not path.is_file():
            print(  # noqa: T201
                f"[evals] llm_wiki SKIPPED: dataset {path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        try:
            sources, qa_cases = load_dataset(path)
        except (ValueError, OSError) as exc:
            print(f"[evals] HARNESS FAILURE: {exc}", flush=True)  # noqa: T201
            raise SystemExit(2) from exc
        dataset_label = str(path)

    started = time.monotonic()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(results_dir)
        if results_dir is not None
        else REPO_ROOT / "evals" / "results" / "llm_wiki" / run_id
    )
    work_root = out_dir / "wiki"
    result = run_eval(work_root, sources, qa_cases)

    aggregate: dict[str, Any] = {
        **result["metrics"],
        "cases_total": len(result["cases"]),
        "duration_s": round(time.monotonic() - started, 2),
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "suite": "llm_wiki",
        "dataset": dataset_label,
        "metrics": result["metrics"],
        "cases": result["cases"],
        "details": result["details"],
        "aggregate": aggregate,
    }
    report_path = write_report(out_dir, report)
    print(f"[evals] llm_wiki aggregate: {aggregate}", flush=True)  # noqa: T201
    print(f"[evals] report: {report_path}", flush=True)  # noqa: T201
    return report


if __name__ == "__main__":
    main()
