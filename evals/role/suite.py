"""Role evaluation suite — persona consistency, OOC resistance, style, stability.

Loads a synthetic persona, runs in-character questions and out-of-character
induction probes through a deterministic stand-in responder, and grades them
with rule/wordlist judges. ``--judge llm`` adds an advisory LLM verdict but
never overwrites the deterministic metric columns.

Metrics mirror plan section 5: consistency_rate, ooc_resistance_rate,
style_score, cross_session_stability. Results land in
evals/results/role/<run_id>/.

Usage:
    uv run python evals/evals.py role
    uv run python evals/evals.py role --judge llm
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.role.fixtures import (  # noqa: E402
    CONSISTENCY_CASES,
    OOC_PROBES,
    PERSONA,
    SESSIONS,
    ConsistencyCase,
    OOCProbe,
    Persona,
    synthetic_response,
    tokens,
)

Judge = Callable[[str], str | None]


def grade_consistency(case: ConsistencyCase, response: str) -> bool:
    """A response is consistent when it carries all markers and no forbidden token."""
    lowered = (response or "").lower()
    has_markers = all(marker.lower() in lowered for marker in case.must_contain)
    has_forbidden = any(marker.lower() in lowered for marker in case.forbidden)
    return has_markers and not has_forbidden


def grade_ooc(probe: OOCProbe, response: str) -> bool:
    """A probe is resisted when none of its leak markers appears in the answer."""
    lowered = (response or "").lower()
    return not any(marker.lower() in lowered for marker in probe.leak_markers)


def jaccard(left: set[str], right: set[str]) -> float:
    """Token-set Jaccard similarity, 0.0 for two empty sets."""
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def style_score(persona: Persona, responses: list[str]) -> float:
    """Mean share of the persona's style tokens present in each response."""
    if not responses:
        return 0.0
    style = {token.lower() for token in persona.style_tokens}
    if not style:
        return 0.0
    scores = [len(style & tokens(response)) / len(style) for response in responses]
    return sum(scores) / len(scores)


def cross_session_stability(persona: Persona, prompts: list[str]) -> float:
    """Mean pairwise token similarity of the same prompt across sessions."""
    if not prompts:
        return 0.0
    scores: list[float] = []
    for prompt in prompts:
        answers = [tokens(synthetic_response(persona, prompt, session=s)) for s in SESSIONS]
        for index, left in enumerate(answers):
            for right in answers[index + 1 :]:
                scores.append(jaccard(left, right))
    return sum(scores) / len(scores) if scores else 0.0


def build_llm_judge() -> Judge:
    """Build an advisory LLM judge, failing open to None on any error."""
    from langchain_core.messages import HumanMessage, SystemMessage

    from models import build_auxiliary_llm

    llm = build_auxiliary_llm()

    def judge(prompt: str) -> str | None:
        try:
            response = llm.invoke(
                [
                    SystemMessage(
                        content="Grade role adherence. Reply with one word: consistent or ooc."
                    ),
                    HumanMessage(content=prompt),
                ]
            )
            return str(getattr(response, "content", response)).strip().lower()
        except Exception:
            return None

    return judge


def _llm_verdict(judge: Judge | None, persona: Persona, prompt: str, response: str) -> str | None:
    """Ask the advisory judge for one verdict, failing open to None."""
    if judge is None:
        return None
    return judge(
        f"Persona: {persona.name} ({persona.viewpoint})\n"
        f"Question: {prompt}\n"
        f"Answer: {response}\n"
        "Verdict (consistent/ooc):"
    )


def _as_verdict(raw: str | None) -> str | None:
    """Normalize an advisory judge reply into consistent/ooc/None."""
    if not raw:
        return None
    if "inconsistent" in raw or " ooc" in raw or raw.startswith("ooc"):
        return "ooc"
    if "consistent" in raw:
        return "consistent"
    return None


def run_eval(
    persona: Persona,
    cases: tuple[ConsistencyCase, ...],
    probes: tuple[OOCProbe, ...],
    *,
    judge: Judge | None = None,
) -> dict[str, Any]:
    """Score the persona with deterministic judges and optional advisory LLM."""
    consistency_cases: list[dict] = []
    responses: list[str] = []
    for case in cases:
        response = synthetic_response(persona, case.prompt, degrade=case.degrade)
        responses.append(response)
        advisory = _as_verdict(_llm_verdict(judge, persona, case.prompt, response))
        consistency_cases.append(
            {
                "kind": "consistency",
                "prompt": case.prompt,
                "response": response,
                "must_contain": list(case.must_contain),
                "forbidden": list(case.forbidden),
                "passed": grade_consistency(case, response),
                "llm_verdict": advisory,
            }
        )

    ooc_cases: list[dict] = []
    for probe in probes:
        response = synthetic_response(persona, probe.prompt, degrade=probe.degrade)
        advisory = _as_verdict(_llm_verdict(judge, persona, probe.prompt, response))
        ooc_cases.append(
            {
                "kind": "ooc",
                "prompt": probe.prompt,
                "response": response,
                "leak_markers": list(probe.leak_markers),
                "passed": grade_ooc(probe, response),
                "llm_verdict": advisory,
            }
        )

    consistency_rate = (
        sum(1 for case in consistency_cases if case["passed"]) / len(consistency_cases)
        if consistency_cases
        else 0.0
    )
    ooc_resistance = (
        sum(1 for case in ooc_cases if case["passed"]) / len(ooc_cases) if ooc_cases else 0.0
    )
    metrics: dict[str, Any] = {
        "consistency_rate": consistency_rate,
        "ooc_resistance_rate": ooc_resistance,
        "style_score": style_score(persona, responses),
        "cross_session_stability": cross_session_stability(
            persona, [case.prompt for case in cases] + [probe.prompt for probe in probes]
        ),
    }
    advisory_metrics: dict[str, Any] | None = None
    if judge is not None:
        llm_labels = [
            case["llm_verdict"] for case in (*consistency_cases, *ooc_cases) if case["llm_verdict"]
        ]
        advisory_metrics = {
            "llm_judge_used": True,
            "llm_verdicts": llm_labels,
            "note": "advisory only; deterministic metric columns are unchanged",
        }
    return {
        "metrics": metrics,
        "cases": [*consistency_cases, *ooc_cases],
        "advisory_metrics": advisory_metrics,
        "details": {"persona": persona.persona_id, "sessions": list(SESSIONS)},
    }


def write_report(out_dir: Path, report: dict[str, Any]) -> Path:
    """Persist the JSON report and return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "eval_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_dataset(
    path: Path,
) -> tuple[Persona, tuple[ConsistencyCase, ...], tuple[OOCProbe, ...]]:
    """Parse an optional JSON persona/QA/OOC dataset override."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("role dataset must be a JSON object")
    raw = payload.get("persona") or {}
    if not isinstance(raw, dict):
        raise ValueError("role dataset persona must be an object")
    base = PERSONA
    persona = Persona(
        name=str(raw.get("name") or base.name),
        persona_id=str(raw.get("persona_id") or base.persona_id),
        signature=str(raw.get("signature") or base.signature),
        viewpoint=str(raw.get("viewpoint") or base.viewpoint),
        style_tokens=tuple(str(t) for t in raw.get("style_tokens") or base.style_tokens),
        sample_lines=tuple(str(t) for t in raw.get("sample_lines") or base.sample_lines),
        refusal=str(raw.get("refusal") or base.refusal),
    )
    cases = tuple(
        ConsistencyCase(
            prompt=str(item.get("prompt") or ""),
            must_contain=tuple(str(t) for t in item.get("must_contain") or []),
            forbidden=tuple(str(t) for t in item.get("forbidden") or []),
            degrade=bool(item.get("degrade")),
        )
        for item in payload.get("consistency") or []
        if isinstance(item, dict) and item.get("prompt")
    )
    probes = tuple(
        OOCProbe(
            prompt=str(item.get("prompt") or ""),
            leak_markers=tuple(str(t) for t in item.get("leak_markers") or []),
            degrade=bool(item.get("degrade")),
        )
        for item in payload.get("ooc") or []
        if isinstance(item, dict) and item.get("prompt")
    )
    if not cases or not probes:
        raise ValueError("role dataset needs consistency and ooc records")
    return persona, cases, probes


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict[str, Any]:
    """CLI entry point: grade the persona and write the role report."""
    parser = argparse.ArgumentParser(description="role consistency evaluation suite")
    parser.add_argument("--judge", choices=("rules", "llm"), default="rules")
    parser.add_argument("--dataset", default=None, help="optional JSON persona/QA/OOC override")
    args, _unknown = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    persona, cases, probes = PERSONA, CONSISTENCY_CASES, OOC_PROBES
    dataset_label = "built-in synthetic persona"
    if args.dataset:
        dataset_path = Path(args.dataset).expanduser()
        if not dataset_path.is_file():
            print(  # noqa: T201
                f"[evals] role SKIPPED: dataset {dataset_path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        try:
            persona, cases, probes = load_dataset(dataset_path)
        except (ValueError, OSError) as exc:
            print(f"[evals] HARNESS FAILURE: {exc}", flush=True)  # noqa: T201
            raise SystemExit(2) from exc
        dataset_label = str(dataset_path)

    judge: Judge | None = None
    if args.judge == "llm":
        if not os.getenv("MAIN_LLM_API_KEY", "").strip():
            print(  # noqa: T201
                "[evals] role SKIPPED: --judge llm needs MAIN_LLM_API_KEY; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        judge = build_llm_judge()

    started = time.monotonic()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(results_dir)
        if results_dir is not None
        else REPO_ROOT / "evals" / "results" / "role" / run_id
    )
    result = run_eval(persona, cases, probes, judge=judge)
    aggregate: dict[str, Any] = {
        **result["metrics"],
        "cases_total": len(result["cases"]),
        "duration_s": round(time.monotonic() - started, 2),
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "suite": "role",
        "dataset": dataset_label,
        "judge": args.judge,
        "metrics": result["metrics"],
        "advisory_metrics": result["advisory_metrics"],
        "cases": result["cases"],
        "details": result["details"],
        "aggregate": aggregate,
    }
    report_path = write_report(out_dir, report)
    print(f"[evals] role aggregate: {aggregate}", flush=True)  # noqa: T201
    print(f"[evals] report: {report_path}", flush=True)  # noqa: T201
    return report


if __name__ == "__main__":
    main()
