"""Shared head+tail clipping for TaskFlow prompt budgets.

One implementation, two consumers: the step judge's result view
(``self_eval._clip_for_judge``) and the ``aggregate_deps`` synthesis prompt
(``tools/_shared.build_task_with_dep_results``). Both need the END of a long
report — the verdict / the final implementation plan lives there — so the middle
is dropped behind a visible marker instead of keeping a head slice.

The clip is a pure string transform: callers own the budget and the wording of
the marker, so the judge's text stays byte-identical while the aggregate path
can say how much it dropped and where the full result still lives.
"""

from __future__ import annotations

__all__ = ["clip_sections", "clip_text_head_tail"]

_DEFAULT_MARKER = "\n\n[... middle omitted ...]\n\n"
_DEFAULT_MIN_BODY_CHARS = 200


def clip_text_head_tail(text: str, limit: int, *, marker: str = _DEFAULT_MARKER) -> str:
    """Head 70% + ``marker`` + tail 30% (no-op when the text fits).

    ``limit <= 0`` disables clipping. When the marker alone would not fit the
    budget, the text degrades to a plain head slice: the caller asked for a hard
    bound, so the bound wins over keeping a tail.
    """
    if limit <= 0 or len(text) <= limit:
        return text
    head = (limit * 7) // 10
    tail = limit - head - len(marker)
    if tail <= 0:
        return text[:limit]
    return text[:head] + marker + text[-tail:]


def clip_sections(
    sections: list[tuple[str, str]],
    *,
    per_dep_cap: int = 4000,
    total_cap: int = 16000,
    min_body_chars: int = _DEFAULT_MIN_BODY_CHARS,
    source_label: str = "the flow's results",
) -> list[str]:
    """Render one bounded section per dependency using water-filling caps.

    Shared by TaskFlow aggregate_deps and board parent-result context; the
    default wording preserves TaskFlow's byte-identical legacy output.
    """
    if not sections:
        return []
    if per_dep_cap <= 0 or total_cap <= 0:
        return [f"### {dep_id}\n{text}" for dep_id, text in sections]
    n = len(sections)
    sizes = [len(text) for _, text in sections]
    if all(size <= per_dep_cap for size in sizes) and sum(sizes) <= total_cap:
        return [f"### {dep_id}\n{text}" for dep_id, text in sections]
    caps = [min(size, per_dep_cap) for size in sizes]
    if total_cap // n < min_body_chars:
        omitted = sum(sizes)
        return [
            f"### upstream results ({n} steps)\n"
            f"[... {omitted} chars from {n} upstream results omitted; "
            f"the full results stay in {source_label} ...]"
        ]
    alloc = [0] * n
    budget = total_cap
    share = budget // n
    for index in range(n):
        take = min(caps[index], share)
        alloc[index] = take
        budget -= take
    active = [i for i in range(n) if alloc[i] < caps[i]]
    while budget > 0 and active:
        step = max(1, budget // len(active))
        progressed = False
        for index in active:
            take = min(caps[index] - alloc[index], step, budget)
            if take > 0:
                alloc[index] += take
                budget -= take
                progressed = True
        active = [i for i in range(n) if alloc[i] < caps[i]]
        if not progressed:
            break
    rendered: list[str] = []
    for (dep_id, text), limit in zip(sections, alloc, strict=True):
        if limit >= len(text):
            rendered.append(f"### {dep_id}\n{text}")
            continue
        note = (
            f"[... {len(text) - limit} chars omitted; the full result stays in {source_label} ...]"
        )
        if limit < min_body_chars:
            rendered.append(f"### {dep_id}\n{note}")
            continue
        rendered.append(
            f"### {dep_id}\n" + clip_text_head_tail(text, limit, marker=f"\n\n{note}\n\n")
        )
    return rendered
