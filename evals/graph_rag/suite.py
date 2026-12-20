"""RAGAS evaluation suite for the multimodal_rag graph-RAG pipeline.

Self-contained run: builds a synthetic fixture corpus, indexes it through the
real production pipeline (FallbackTxtParser → auxiliary-LLM entity extraction →
SNKV storages), queries it, then scores answers with RAGAS metrics
(Faithfulness, AnswerRelevancy, LLMContextRecall, ContextPrecision) plus the
deterministic EM/F1 columns and an optional auxiliary correctness judge.

All artifacts land under evals/results/graph_rag/<run_id>/ — never src/rag/:
- eval_report.json        — aggregate + per-sample scores + collected samples
- ragas_scores.csv        — the full RAGAS per-sample report (result.to_pandas())
- ragas_scores_<mode>.csv — per-mode RAGAS report when several modes are run

Usage:
    uv run --group evals python evals/evals.py graph_rag
    uv run --group evals python evals/evals.py graph_rag --modes all
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
import types
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "skills" / "builtin" / "core" / "multimodal_rag" / "scripts"
for _path in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


from evals.graph_rag.answer_correctness import (  # noqa: E402 — sys.path is prepared above
    em,
    f1 as f1_score,
    llm_correctness,
)
from evals.graph_rag.corpus import CORPUS, QA_PAIRS  # noqa: E402
from evals.graph_rag.metric_policy import (  # noqa: E402 — sys.path is prepared above
    embedding_metric_policy as _embedding_metric_policy,
)

ALL_MODES = ("mix", "local", "global", "hybrid", "path")
DEFAULT_MODES = ("mix", "path")


def _install_vertexai_stub() -> None:
    """Satisfy ragas 0.4.3's import of langchain_community.chat_models.vertexai.

    That module was removed from langchain-community (superseded by the
    langchain-google-vertexai partner package). ragas only references the class
    in a provider factory this project never selects, so an inert stand-in is
    sufficient.

    ragas AND langchain-community both live in the ``evals`` dependency group
    now (the harness is their only consumer) — run this suite with
    ``uv run --group evals python evals/evals.py graph_rag``.
    """
    # Eval-only dependency (the `evals` group): unresolved in the default env.
    import langchain_community.chat_models  # noqa: F401  # pyright: ignore[reportMissingImports]

    module = types.ModuleType("langchain_community.chat_models.vertexai")

    class ChatVertexAI:
        """Inert stand-in — never instantiated by this project's eval runs."""

    setattr(module, "ChatVertexAI", ChatVertexAI)
    sys.modules["langchain_community.chat_models.vertexai"] = module


_install_vertexai_stub()

# graph_rag and the rag scripts resolve only under runtime sys.path entries
# (project root + the skill's scripts dir), so they are imported dynamically.
graph_rag_base = importlib.import_module("graph_rag.base")
graph_rag_core = importlib.import_module("graph_rag.core")
rag_index_module = importlib.import_module("rag_index")
file_index = getattr(importlib.import_module("rag_index"), "file_index")
query = getattr(importlib.import_module("rag_query"), "query")


def resolve_modes(argument: str) -> list[str]:
    """Resolve a --modes value: 'all' expands to every mode, else comma-split.

    Defaults are applied by the caller; an empty/comma-only value falls back to
    ``DEFAULT_MODES`` so a malformed flag cannot silently run zero modes.
    """
    value = argument.strip()
    if value.lower() == "all":
        return list(ALL_MODES)
    modes = [mode.strip() for mode in value.split(",") if mode.strip()]
    return modes or list(DEFAULT_MODES)


async def _answer(question: str, rag, query_param_cls, mode: str) -> str:
    """Generate an answer, preserving the original pipeline path for mix mode."""
    if mode == "mix":
        response = await await_query(question)
        if response.startswith("[Error]"):
            raise RuntimeError(f"pipeline query failed for {question!r}: {response}")
        return response.removeprefix("[Answer] ")
    answer = str(
        await rag.lightrag.aquery(question, param=query_param_cls(mode=mode)) or ""
    ).strip()
    if not answer:
        raise RuntimeError(f"pipeline query failed for {question!r} in mode {mode}")
    return answer


# Bound separately so tests can stub the answer path without importing rag_query.
async def await_query(question: str) -> str:
    """Call the production query helper for the default mix mode."""
    return str(await query(question, parser="fallback_txt"))


async def _collect_samples(work_dir: Path, mode: str) -> list[dict]:
    """Index the fixture corpus once and gather RAGAS samples for one mode."""
    eval_src = work_dir / "src"
    for module in (graph_rag_core, graph_rag_base, rag_index_module):
        setattr(module, "SRC_DIR", eval_src)

    docs_dir = work_dir / "corpus"
    marker = work_dir / ".indexed"
    if not marker.exists():
        docs_dir.mkdir(parents=True, exist_ok=True)
        for name, text in CORPUS.items():
            (docs_dir / name).write_text(text, encoding="utf-8")
        for name in CORPUS:
            await file_index(str(docs_dir / name), "evals", parser="fallback_txt")
        marker.write_text("ok", encoding="utf-8")

    graph_rag_pkg = importlib.import_module("graph_rag")
    get_rag_anything = getattr(graph_rag_pkg, "get_rag_anything")
    lightrag_module = importlib.import_module("graph_rag.vendored_lightrag")
    query_param_cls = getattr(lightrag_module, "QueryParam")

    rag = await get_rag_anything(parser="fallback_txt")

    samples: list[dict] = []
    for item in QA_PAIRS:
        question = item.question
        response = await _answer(question, rag, query_param_cls, mode)
        raw_context = await rag.lightrag.aquery(
            question, param=query_param_cls(only_need_context=True, mode=mode)
        )
        contexts = [c for c in str(raw_context).split("\n----\n") if c.strip()] or [
            str(raw_context)
        ]
        samples.append(
            {
                "user_input": question,
                "response": response,
                "retrieved_contexts": contexts,
                "reference": item.reference,
                "gold_passages": list(item.gold_passages),
                "gold_entities": list(item.gold_entities),
                "category": item.category,
                "hops": item.hops,
            }
        )
        print(f"  collected [{mode}]: {question}")  # noqa: T201
    return samples


def aggregate_by_category(samples: list[dict], scores: list[dict]) -> dict[str, dict]:
    """Group per-sample scores by QA category with counts and metric means."""
    grouped: dict[str, dict] = {}
    for sample, score in zip(samples, scores, strict=True):
        category = str(sample.get("category") or "unknown")
        bucket = grouped.setdefault(category, {"count": 0, "totals": {}})
        bucket["count"] += 1
        for key, value in score.items():
            if isinstance(value, int | float) and not isinstance(value, bool):
                bucket["totals"][key] = bucket["totals"].get(key, 0.0) + float(value)
    return {
        category: {
            "count": bucket["count"],
            **{key: total / bucket["count"] for key, total in sorted(bucket["totals"].items())},
        }
        for category, bucket in sorted(grouped.items())
    }


def _run_mode(mode: str, work_dir: Path, results_dir: Path, *, with_llm_judge: bool) -> dict:
    """Collect samples for one mode, score them with RAGAS, and persist artifacts."""
    from models import build_auxiliary_llm, last_embed_error, try_build_embed_model

    # The `evals` dependency group (see pyproject.toml) — these are unresolved in
    # the default environment on purpose: run with `uv run --group evals`.
    from ragas import EvaluationDataset, evaluate  # pyright: ignore[reportMissingImports]
    from ragas.embeddings import LangchainEmbeddingsWrapper  # pyright: ignore[reportMissingImports]
    from ragas.llms import LangchainLLMWrapper  # pyright: ignore[reportMissingImports]
    from ragas.metrics import (  # pyright: ignore[reportMissingImports]
        AnswerRelevancy,
        ContextPrecision,
        Faithfulness,
        LLMContextRecall,
    )

    print(f"[evals] run {mode} — indexing corpus + collecting samples …")  # noqa: T201
    samples = asyncio.run(_collect_samples(work_dir, mode))

    print(f"[evals] scoring {len(samples)} samples with RAGAS …")  # noqa: T201
    embed = try_build_embed_model()
    metric_names, skipped_metrics = _embedding_metric_policy(embed is not None)
    if embed is None:
        print(  # noqa: T201
            f"[evals] embedding unavailable ({last_embed_error()}); skipping {skipped_metrics}"
        )
    factories = {
        "faithfulness": Faithfulness,
        "answer_relevancy": AnswerRelevancy,
        "context_recall": LLMContextRecall,
        "context_precision": ContextPrecision,
    }
    evaluate_kwargs = {
        "dataset": EvaluationDataset.from_list(samples),
        "metrics": [factories[name]() for name in metric_names],
        "llm": LangchainLLMWrapper(build_auxiliary_llm()),
    }
    if embed is not None:
        evaluate_kwargs["embeddings"] = LangchainEmbeddingsWrapper(embed)
    result = evaluate(**evaluate_kwargs)

    # ragas 0.4.3 stubs evaluate() as returning an Executor while the runtime
    # object is a Result with to_pandas(); access it dynamically.
    frame = getattr(result, "to_pandas")()
    present = [c for c in metric_names if c in frame.columns]

    judge = _build_judge(with_llm_judge)
    scores = frame[present].to_dict(orient="records")
    em_values = [em(str(s["response"]), str(s["reference"])) for s in samples]
    f1_values = [f1_score(str(s["response"]), str(s["reference"])) for s in samples]
    llm_values = [llm_correctness(str(s["response"]), str(s["reference"]), judge) for s in samples]
    frame["em"] = em_values
    frame["f1"] = f1_values
    frame["llm_correctness"] = llm_values
    for score, em_value, f1_value, llm_value in zip(
        scores, em_values, f1_values, llm_values, strict=True
    ):
        score["em"] = em_value
        score["f1"] = f1_value
        score["llm_correctness"] = llm_value

    report_columns = [*present, "em", "f1", "llm_correctness"]
    aggregate = {key: float(frame[key].mean()) for key in present}
    aggregate["em"] = float(frame["em"].mean())
    aggregate["f1"] = float(frame["f1"].mean())

    print("\n[evals] per-sample scores:")  # noqa: T201
    print(frame[["user_input", *report_columns]].to_string(index=False))  # noqa: T201
    print("\n[evals] aggregate:")  # noqa: T201
    print(frame[[*present, "em", "f1"]].mean().to_string())  # noqa: T201

    report = {
        "mode": mode,
        "embedding_available": embed is not None,
        "skipped_metrics": skipped_metrics,
        "aggregate": aggregate,
        "by_category": aggregate_by_category(samples, scores),
        "samples": samples,
        "scores": scores,
    }
    report_path = results_dir / f"eval_report_{mode}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    frame.to_csv(results_dir / f"ragas_scores_{mode}.csv", index=False)
    print(f"[evals] RAGAS report: {results_dir / f'ragas_scores_{mode}.csv'}")  # noqa: T201
    print(f"[evals] mode report:  {report_path}")  # noqa: T201
    return report


def _build_judge(enabled: bool):
    """Build an auxiliary correctness judge when enabled, else return None."""
    if not enabled:
        return None

    from models import build_auxiliary_llm

    llm = build_auxiliary_llm()

    def judge(prompt: str) -> str:
        return str(llm.invoke(prompt))

    return judge


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict:
    """Run the full eval for the requested modes and write the combined report."""
    parser = argparse.ArgumentParser(description="RAGAS graph-RAG evaluation suite")
    parser.add_argument(
        "--modes",
        default=",".join(DEFAULT_MODES),
        help="comma-separated modes, or 'all' for mix/local/global/hybrid/path",
    )
    parser.add_argument(
        "--llm-judge",
        action="store_true",
        help="enable the auxiliary LLM correctness judge (advisory)",
    )
    # evals.py dispatches here with the suite name still in sys.argv[1:];
    # parse_known_args keeps the documented `python evals.py graph_rag` form.
    args, _unknown = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    modes = resolve_modes(args.modes)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(results_dir) if results_dir else REPO_ROOT / "evals" / "results" / "graph_rag" / run_id
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = out_dir / "work"

    by_mode: dict[str, dict] = {}
    for mode in modes:
        by_mode[mode] = _run_mode(mode, work_dir, out_dir, with_llm_judge=args.llm_judge)

    primary = "mix" if "mix" in by_mode else modes[0]
    report = {
        "run_id": run_id,
        "modes": modes,
        "primary_mode": primary,
        "by_mode": by_mode,
        "aggregate": by_mode[primary]["aggregate"],
        "by_category": by_mode[primary]["by_category"],
        "embedding_available": by_mode[primary]["embedding_available"],
        "skipped_metrics": by_mode[primary]["skipped_metrics"],
        "samples": by_mode[primary]["samples"],
        "scores": by_mode[primary]["scores"],
    }
    report_path = out_dir / "eval_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[evals] full report:  {report_path}")  # noqa: T201
    return report


if __name__ == "__main__":
    main()
