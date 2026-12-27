"""MemoryAgentBench eval suite: multi-session recall and compaction loss.

The suite simulates the plan's flow without a real LLM: it ingests several
sessions, applies a deterministic *history projection* as the compaction
stand-in, then asks a cross-session recall question against both views. Scores
cover recall@k of the gold sessions, answer EM/F1, a deterministic memory-
deviation proxy, and delta-recall (after minus before) that quantifies the
information lost to compaction.

Usage:
    uv run python evals/evals.py memory_agent_bench
    uv run python evals/evals.py memory_agent_bench --dataset /path/to/tasks.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.graph_rag.answer_correctness import em, f1, normalize_text  # noqa: E402
from evals.memory_agent_bench.dataset import (  # noqa: E402
    BUILTIN_TASKS,
    DATASET_ENV_VAR,
    MemoryTask,
    Session,
    load_dataset,
)

SUITE = "memory_agent_bench"
TOP_KS = (1, 2, 3)
_ANSWER_RE = re.compile(r"Answer:\s*([^.]*)", re.IGNORECASE)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "be",
        "does",
        "for",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "the",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
    }
)


def content_tokens(text: str) -> list[str]:
    """Lowercase content words used for the deterministic relevance score."""
    return [token for token in normalize_text(text).split() if token not in _STOPWORDS]


def project_sessions(
    sessions: tuple[Session, ...], *, keep_recent: int = 1, summary_chars: int = 48
) -> tuple[Session, ...]:
    """Deterministic compaction stand-in: prefix summary plus recent turns.

    No model is called. Each session collapses to one message made of a prefix
    of its history and its most recent message(s), so facts buried mid-history
    become harder to retrieve and the resulting recall drop is measurable.
    """
    projected: list[Session] = []
    for session in sessions:
        head = session.text[:summary_chars]
        tail = " ".join(session.messages[-keep_recent:]) if keep_recent else ""
        projected.append(Session(session.session_id, (f"{head} {tail}".strip(),)))
    return tuple(projected)


def session_score(question: str, session: Session) -> float:
    """Relevance score: summed occurrences of the question's content words."""
    weights = content_tokens(question)
    tokens = normalize_text(session.text).split()
    return float(sum(tokens.count(token) for token in weights))


def rank_sessions(question: str, sessions: tuple[Session, ...], k: int) -> list[str]:
    """Session ids ordered by relevance (ties keep fixture order)."""
    scored = sorted(
        enumerate(sessions),
        key=lambda pair: (-session_score(question, pair[1]), pair[0]),
    )
    return [session.session_id for _, session in scored[:k]]


def recall_at_k(ranked: list[str], gold_refs: tuple[str, ...], k: int) -> float:
    """Fraction of gold sessions present in the top-k ranked sessions."""
    if not gold_refs or k <= 0:
        return 0.0
    return len(set(ranked[:k]) & set(gold_refs)) / len(set(gold_refs))


def extract_answer(
    sessions: tuple[Session, ...], ranked: list[str], question: str, *, limit: int = 1
) -> str:
    """Read ``Answer:`` cues from the top-ranked sessions, or the best message."""
    by_id = {session.session_id: session for session in sessions}
    cues: list[str] = []
    fallback: tuple[float, str] = (float("-inf"), "")
    for session_id in ranked[:limit]:
        session = by_id.get(session_id)
        if session is None:
            continue
        for message in session.messages:
            match = _ANSWER_RE.search(message)
            if match:
                cues.append(match.group(1).strip())
            else:
                score = session_score(question, Session(session_id, (message,)))
                if score > fallback[0]:
                    fallback = (score, message.strip()[:200])
    if cues:
        return " ".join(cues)
    return fallback[1]


def is_deviation(predicted: str, gold: str) -> bool:
    """True when a topical answer disagrees with gold (token-overlap proxy).

    A non-empty, non-equal answer that still shares at least half of the gold
    tokens is treated as a contradiction rather than a harmless miss.
    """
    if not predicted.strip() or em(predicted, gold) == 1.0:
        return False
    gold_tokens = set(normalize_text(gold).split())
    if not gold_tokens:
        return False
    predicted_tokens = set(normalize_text(predicted).split())
    return len(predicted_tokens & gold_tokens) / len(gold_tokens) >= 0.5


def run_eval(tasks: tuple[MemoryTask, ...]) -> dict[str, Any]:
    """Score every task before and after the deterministic compaction pass."""
    cases: list[dict[str, Any]] = []
    max_k = max(TOP_KS)
    totals: dict[str, float] = {}

    def add(key: str, value: float) -> None:
        totals[key] = totals.get(key, 0.0) + value

    for task in tasks:
        before = rank_sessions(task.question, task.sessions, max_k)
        compacted = project_sessions(task.sessions)
        after = rank_sessions(task.question, compacted, max_k)
        predicted_before = extract_answer(task.sessions, before, task.question)
        predicted_after = extract_answer(compacted, after, task.question)
        deviation = is_deviation(predicted_after, task.gold_answer)
        case: dict[str, Any] = {
            "task_id": task.task_id,
            "question": task.question,
            "gold_answer": task.gold_answer,
            "gold_session_refs": list(task.gold_session_refs),
            "ranked_before": before,
            "ranked_after": after,
            "predicted_before": predicted_before,
            "predicted_after": predicted_after,
            "answer_em_before": em(predicted_before, task.gold_answer),
            "answer_f1_before": f1(predicted_before, task.gold_answer),
            "answer_em": em(predicted_after, task.gold_answer),
            "answer_f1": f1(predicted_after, task.gold_answer),
            "memory_deviation": deviation,
        }
        for k in TOP_KS:
            before_recall = recall_at_k(before, task.gold_session_refs, k)
            after_recall = recall_at_k(after, task.gold_session_refs, k)
            case[f"recall@{k}"] = before_recall
            case[f"recall_after@{k}"] = after_recall
            case[f"delta_recall@{k}"] = after_recall - before_recall
            add(f"recall@{k}", before_recall)
            add(f"recall_after@{k}", after_recall)
            add(f"delta_recall@{k}", after_recall - before_recall)
        add("answer_em", case["answer_em"])
        add("answer_f1", case["answer_f1"])
        add("answer_em_before", case["answer_em_before"])
        add("answer_f1_before", case["answer_f1_before"])
        add("memory_deviation_rate", float(deviation))
        cases.append(case)

    count = len(tasks) or 1
    metrics = {key: value / count for key, value in totals.items()}
    return {"metrics": metrics, "cases": cases}


def write_report(out_dir: Path, report: dict[str, Any]) -> Path:
    """Persist the JSON report and return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "eval_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict[str, Any]:
    """CLI entry: run the suite and write evals/results/memory_agent_bench/<id>/."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == SUITE:
        args_list = args_list[1:]
    parser = argparse.ArgumentParser(description=SUITE)
    parser.add_argument("--dataset", default=None, help="optional JSON/JSONL task override")
    args, _unknown = parser.parse_known_args(args_list)

    tasks = BUILTIN_TASKS
    dataset_label = "built-in multi-session fixture"
    dataset_path = args.dataset or os.environ.get(DATASET_ENV_VAR, "").strip() or None
    if dataset_path:
        path = Path(dataset_path).expanduser()
        if not path.is_file():
            print(  # noqa: T201
                f"[evals] {SUITE} SKIPPED: dataset {path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        try:
            tasks = load_dataset(path)
        except (ValueError, OSError) as exc:
            print(f"[evals] HARNESS FAILURE: {exc}", flush=True)  # noqa: T201
            raise SystemExit(2) from exc
        dataset_label = str(path)

    started = time.monotonic()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(results_dir)
        if results_dir is not None
        else REPO_ROOT / "evals" / "results" / SUITE / run_id
    )
    result = run_eval(tasks)
    aggregate: dict[str, Any] = {
        **result["metrics"],
        "cases_total": len(result["cases"]),
        "duration_s": round(time.monotonic() - started, 2),
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "suite": SUITE,
        "dataset": dataset_label,
        "metrics": result["metrics"],
        "cases": result["cases"],
        "aggregate": aggregate,
    }
    report_path = write_report(out_dir, report)
    print(f"[evals] {SUITE} aggregate: {aggregate}", flush=True)  # noqa: T201
    print(f"[evals] report: {report_path}", flush=True)  # noqa: T201
    return report


if __name__ == "__main__":
    main()
