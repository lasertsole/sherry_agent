"""Per-task tool-batching and multi-file-patch metrics (main + descendants).

Two standing metrics, both read from the process-level observation ledger
installed by the deepswe suite (``evals.shared.tool_ledger``):

* ``batching`` — the size of each ``AIMessage.tool_calls`` array emitted by the
  model, observed at the model-response seam via ``TOOL_BATCH_OBSERVED``
  (``InvalidToolCallRepairMiddleware``'s innermost wrap_model_call). LangGraph
  1.3 sends each pending tool call separately to ToolNode, so the ToolNode
  cannot reconstruct the grouping; the model response can. Reports a
  distribution of batch sizes, the multi-tool batch rate and the largest batch.
* ``parallel_execution`` — timing-based observation of whether tool calls
  actually overlapped in wall-clock time (start = ``ts - duration_ms``).  The
  model-batching metric above only measures the intent/array size emitted by
  one AIMessage; this block measures observed concurrency (max simultaneous
  calls, parallel call count, busy/makespan factor).
* ``multi_file_patch`` — how many ``patch_file`` calls actually touched 2+
  distinct files.  ``patch_file`` has two modes: ``patch`` (a ``*** Begin
  Patch`` document that may touch one or several files) and str_replace
  (``file_path``/``old_string``/``new_string``).  The ledger extracts the patch
  document's operation-header paths before clipping its body, so a patch-mode
  call with a single file is NOT counted as multi-file.

Both metrics cover the main session and every descendant run; the trajectory
ledger is not used (it only projects the main session).  Missing ledger -> an
honest ``available=False`` block, never a fabricated zero.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from evals.shared.tool_ledger import ToolCallLedger, current, extract_patch_paths

_PATCH_TOOL = "patch_file"


def _descendant_session_ids(main_session_id: str) -> list[str]:
    """Child session keys of every descendant run (empty when registry is gone)."""
    try:
        from agent.tools.subagent.registry.queries import list_descendant_runs
        from agent.tools.subagent.registry.session_keys import denormalize_session_key

        runs = list_descendant_runs(denormalize_session_key(main_session_id))
    except Exception:  # noqa: BLE001 - registry is in-process; never fail the eval
        return []
    return [key for run in runs if (key := str(getattr(run, "child_session_key", "") or ""))]


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "available": False,
        "source": "unavailable",
        "reason": reason,
        "main": None,
        "subagents": 0,
        "batching": None,
        "parallel_execution": None,
        "multi_file_patch": None,
    }


def _batch_analysis(batches: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarise one merged batch stream (pure; exposed for tests)."""
    sizes = [int(batch.get("batch_size") or 0) for batch in batches]
    sizes = [size for size in sizes if size > 0]
    total = len(sizes)
    distribution = Counter(sizes)
    multi = sum(count for size, count in distribution.items() if size > 1)
    return {
        "batches": total,
        "tool_calls": sum(sizes),
        "by_size": {str(size): distribution[size] for size in sorted(distribution)},
        "multi_tool_batches": multi,
        "multi_tool_batch_rate": round(multi / total, 4) if total else None,
        "mean_batch_size": round(sum(sizes) / total, 4) if total else None,
        "max_batch_size": max(sizes) if sizes else 0,
    }


def _patch_paths(call: dict[str, Any]) -> list[str]:
    """Distinct file paths touched by a patch-mode patch_file call."""
    args = call.get("args") or {}
    recorded = args.get("patch_file_paths")
    if isinstance(recorded, list):
        return [str(path) for path in recorded if str(path).strip()]
    text = args.get("patch")
    if isinstance(text, str) and text.strip():
        return extract_patch_paths(text)
    return []


def _patch_analysis(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Count patch_file calls by mode and how many actually touched 2+ files."""
    patch_calls = [call for call in calls if str(call.get("tool_name") or "") == _PATCH_TOOL]
    patch_mode = 0
    multi = 0
    str_replace = 0
    for call in patch_calls:
        args = call.get("args") or {}
        text = args.get("patch")
        if not (isinstance(text, str) and text.strip()):
            str_replace += 1
            continue
        patch_mode += 1
        if len(_patch_paths(call)) >= 2:
            multi += 1
    total = len(patch_calls)
    return {
        "patch_file_calls": total,
        "patch_mode_calls": patch_mode,
        "multi_file_patch_calls": multi,
        "single_file_patch_calls": total - multi,
        "str_replace_calls": str_replace,
        "multi_file_patch_rate": round(multi / total, 4) if total else None,
        "multi_file_patch_mode_rate": round(multi / patch_mode, 4) if patch_mode else None,
    }


def _parallel_analysis(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Observed tool-call overlap from the ledger's completion timestamps.

    ``ToolCallLedger.record`` stores completion ``ts`` and tool ``duration_ms``;
    the call's start is ``ts - duration_ms/1000``. Touching intervals
    (``end == next start``) are NOT concurrent; intervals are half-open.
    """
    intervals: list[tuple[float, float]] = []
    for call in calls:
        ts = call.get("ts")
        duration_ms = call.get("duration_ms")
        if not isinstance(ts, (int, float)) or not isinstance(duration_ms, (int, float)):
            continue
        if duration_ms < 0:
            continue
        end = float(ts)
        intervals.append((end - float(duration_ms) / 1000.0, end))
    if not intervals:
        return {
            "calls": 0,
            "parallel_calls": 0,
            "parallel_call_rate": None,
            "max_concurrency": 0,
            "parallel_clusters": 0,
            "busy_time_ms": 0.0,
            "makespan_ms": 0.0,
            "concurrency_factor": None,
            "overlap_saved_ms": 0.0,
            "source": "tool_call_timestamps",
        }

    events: list[tuple[float, int, int]] = []
    for index, (start, end) in enumerate(intervals):
        events.append((start, 1, index))
        events.append((end, -1, index))
    # At the same instant, end (-1) sorts before start (+1): half-open intervals.
    events.sort(key=lambda item: (item[0], item[1]))
    active: set[int] = set()
    parallel_ids: set[int] = set()
    max_concurrency = 0
    for _t, delta, index in events:
        if delta == 1:
            active.add(index)
            if len(active) > 1:
                parallel_ids.update(active)
            max_concurrency = max(max_concurrency, len(active))
        else:
            active.discard(index)

    sorted_intervals = sorted(intervals)
    clusters: list[int] = []
    cluster_end: float | None = None
    cluster_size = 0
    for start, end in sorted_intervals:
        if cluster_end is None or start >= cluster_end:
            if cluster_end is not None:
                clusters.append(cluster_size)
            cluster_size = 1
            cluster_end = end
        else:
            cluster_size += 1
            cluster_end = max(cluster_end, end)
    if cluster_end is not None:
        clusters.append(cluster_size)

    busy_time = sum(end - start for start, end in intervals)
    makespan = max(end for _start, end in intervals) - min(start for start, _end in intervals)
    return {
        "calls": len(intervals),
        "parallel_calls": len(parallel_ids),
        "parallel_call_rate": round(len(parallel_ids) / len(intervals), 4),
        "max_concurrency": max_concurrency,
        "parallel_clusters": sum(1 for size in clusters if size >= 2),
        "busy_time_ms": round(busy_time * 1000.0, 2),
        "makespan_ms": round(makespan * 1000.0, 2),
        "concurrency_factor": round(busy_time / makespan, 4) if makespan > 0 else None,
        "overlap_saved_ms": round(max(0.0, busy_time - makespan) * 1000.0, 2),
        "source": "tool_call_timestamps",
    }


def _multi_file_opportunities(batches: list[dict[str, Any]]) -> int:
    """Batches that issued 2+ single-file patch_file calls on different files."""
    opportunities = 0
    for batch in batches:
        calls = batch.get("calls") or []
        patch_calls = [
            call
            for call in calls
            if isinstance(call, dict) and str(call.get("name") or "") == _PATCH_TOOL
        ]
        if len(patch_calls) < 2:
            continue
        if any(str((call.get("args") or {}).get("patch") or "").strip() for call in patch_calls):
            continue
        files = {
            str((call.get("args") or {}).get("file_path") or "").strip() for call in patch_calls
        }
        files.discard("")
        if len(files) >= 2:
            opportunities += 1
    return opportunities


def analyze_calls(batches: list[dict[str, Any]], calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure combination of the metrics over pre-merged streams."""
    patch = _patch_analysis(calls)
    patch["multi_file_opportunity_batches"] = _multi_file_opportunities(batches)
    return {
        "batching": _batch_analysis(batches),
        "parallel_execution": _parallel_analysis(calls),
        "multi_file_patch": patch,
    }


def analyze_task(main_session_id: str, ledger: ToolCallLedger | None = None) -> dict[str, Any]:
    """Per-task metric over the main session and all descendants."""
    store = ledger or current()
    if store is None:
        return _unavailable("no tool-call ledger installed")

    session_ids = [main_session_id, *_descendant_session_ids(main_session_id)]
    batches: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    main_calls: list[dict[str, Any]] = []
    subagent_calls: list[dict[str, Any]] = []
    for index, session_id in enumerate(session_ids):
        batches.extend(store.batch_snapshot(session_id))
        session_calls = store.snapshot(session_id)
        calls.extend(session_calls)
        if index == 0:
            main_calls.extend(session_calls)
        else:
            subagent_calls.extend(session_calls)

    if not batches and not calls:
        return _unavailable("no tool batches or calls observed")

    merged = analyze_calls(batches, calls)
    parallel = merged["parallel_execution"]
    parallel["main"] = _parallel_analysis(main_calls)
    parallel["subagents"] = _parallel_analysis(subagent_calls)
    return {
        "available": True,
        "source": "tool_node_ledger",
        "reason": "",
        "main": _batch_analysis(store.batch_snapshot(main_session_id)),
        "subagents": len(session_ids) - 1,
        "batching": merged["batching"],
        "parallel_execution": parallel,
        "multi_file_patch": merged["multi_file_patch"],
    }


def summary_line(block: dict[str, Any]) -> str:
    """One-line console form of a per-task tool-batching block."""
    if not block.get("available"):
        return f"tool_batching: unavailable ({block.get('reason', '')})"
    batching = block.get("batching") or {}
    patch = block.get("multi_file_patch") or {}
    parallel = block.get("parallel_execution") or {}
    return (
        f"tool_batching: batches={batching.get('batches', 0)} "
        f"max={batching.get('max_batch_size', 0)} "
        f"multi_rate={batching.get('multi_tool_batch_rate') or 0:.3f} "
        f"multi_file_patch={patch.get('multi_file_patch_calls', 0)}/"
        f"{patch.get('patch_mode_calls', 0)}mode/"
        f"{patch.get('multi_file_opportunity_batches', 0)}opp "
        f"parallel={parallel.get('parallel_calls', 0)}/"
        f"{batching.get('tool_calls', 0)} "
        f"max_conc={parallel.get('max_concurrency', 0)}"
    )


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Run-level rollup of the per-task tool-batching blocks."""
    rows = [result.get("tool_batching") or {} for result in results]
    available = [row for row in rows if row.get("available")]
    batches = sum(int((row.get("batching") or {}).get("batches") or 0) for row in available)
    multi = sum(
        int((row.get("batching") or {}).get("multi_tool_batches") or 0) for row in available
    )
    tool_calls = sum(int((row.get("batching") or {}).get("tool_calls") or 0) for row in available)
    multi_file = sum(
        int((row.get("multi_file_patch") or {}).get("multi_file_patch_calls") or 0)
        for row in available
    )
    patch_mode = sum(
        int((row.get("multi_file_patch") or {}).get("patch_mode_calls") or 0) for row in available
    )
    patch_calls = sum(
        int((row.get("multi_file_patch") or {}).get("patch_file_calls") or 0) for row in available
    )
    parallel_calls = sum(
        int((row.get("parallel_execution") or {}).get("parallel_calls") or 0) for row in available
    )
    parallel_max_concurrency = max(
        (
            int((row.get("parallel_execution") or {}).get("max_concurrency") or 0)
            for row in available
        ),
        default=0,
    )
    return {
        "tasks": len(results),
        "available_tasks": len(available),
        "total_batches": batches,
        "total_batched_tool_calls": tool_calls,
        "multi_tool_batches": multi,
        "multi_tool_batch_rate": round(multi / batches, 4) if batches else None,
        "patch_file_calls": patch_calls,
        "patch_mode_calls": patch_mode,
        "multi_file_patch_calls": multi_file,
        "multi_file_opportunity_batches": sum(
            int((row.get("multi_file_patch") or {}).get("multi_file_opportunity_batches") or 0)
            for row in available
        ),
        "parallel_calls": parallel_calls,
        "max_concurrency": parallel_max_concurrency,
        "policy": (
            "batching = AIMessage.tool_calls array size at the model-response seam "
            "(TOOL_BATCH_OBSERVED wrap_model_call); parallel_execution = observed "
            "wall-clock overlap from tool call ts/duration_ms; multi_file_patch = "
            "patch_file calls whose patch document touches 2+ distinct files "
            "(patch_mode_calls separately counts any non-empty args.patch, including "
            "single-file patch mode). Main session + every descendant run."
        ),
    }


__all__ = [
    "analyze_calls",
    "analyze_task",
    "summary",
    "summary_line",
]
