"""Shared building blocks for the five-dimension coverage ratchet gates.

Every gate in this directory follows the same data flow: matrix tests self-report
structured JSON shards, the gate merges them, then compares the merged view with
a checked-in baseline that may only improve. This module centralises the parts
that used to be copy-pasted between ``check_fsm_coverage`` and
``check_recovery_coverage``:

* :func:`load_shards` reads and validates ``*.json`` shards in a directory;
* :func:`merge_cells` merges them with either ``flag`` (min, so one bad shard
  cannot be masked) or ``count`` (max) semantics;
* :func:`compare_baseline` returns human-readable ratchet violations;
* :func:`run_gate` drives the ``--update`` / bootstrap / enforce lifecycle and
  owns the exit code and stderr messages.

The functions are deliberately generic (callers pass the collection key, the
metadata fields and the covered mode) so new gates need only a registry/loader
plus their domain rules.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Literal

SCHEMA = 1

CoveredMode = Literal["flag", "count"]


def load_shards(
    output_dir: Path, *, collection_key: str, missing_message: str | None = None
) -> list[dict]:
    """Load every ``*.json`` shard under ``output_dir``.

    Rejects shards with an unsupported schema or a non-object ``collection_key``
    payload. Returns the decoded payloads sorted by filename for determinism.
    @param output_dir Directory holding the shard files.
    @param collection_key Top-level object key the gate cares about (e.g. ``cells``).
    @param missing_message Error text when the directory has no shards.
    @returns The decoded shard payloads.
    """
    shard_paths = sorted(Path(output_dir).glob("*.json"))
    if not shard_paths:
        raise ValueError(missing_message or f"no coverage shards found in {output_dir}")
    shards: list[dict] = []
    for path in shard_paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema") != SCHEMA:
            raise ValueError(f"unsupported coverage schema in {path}")
        collection = payload.get(collection_key) or {}
        if not isinstance(collection, dict):
            raise ValueError(f"{collection_key} in {path} is not an object")
        shards.append(payload)
    return shards


def merge_cells(
    shards: list[dict],
    *,
    key: str,
    metadata: tuple[str, ...] = (),
    covered_mode: CoveredMode = "count",
) -> dict[str, dict]:
    """Merge cell maps from several shards into one.

    ``flag`` mode takes the minimum ``covered`` across shards (a cell is covered
    only when every shard that saw it covered it); ``count`` mode takes the max.
    Metadata fields must agree across shards or a ``ValueError`` is raised.
    @param shards Decoded shard payloads (see :func:`load_shards`).
    @param key Top-level key holding the cell map.
    @param metadata Fields treated as immutable identity; conflicts are errors.
    @param covered_mode ``flag`` (min) or ``count`` (max).
    @returns Sorted ``{cell: {**metadata, covered}}`` map.
    """
    merged: dict[str, dict] = {}
    for payload in shards:
        for cell, data in (payload.get(key) or {}).items():
            if not isinstance(data, dict):
                raise ValueError(f"cell {cell!r} is not an object")
            entry: dict[str, Any] = {field: str(data.get(field) or "") for field in metadata}
            entry["covered"] = int(data.get("covered") or 0)
            existing = merged.get(cell)
            if existing is None:
                merged[cell] = entry
                continue
            for field in metadata:
                if existing[field] != entry[field]:
                    raise ValueError(
                        f"cell {cell!r} has conflicting {field}: "
                        f"{existing[field]!r} vs {entry[field]!r}"
                    )
            if covered_mode == "flag":
                existing["covered"] = min(existing["covered"], entry["covered"])
            else:
                existing["covered"] = max(existing["covered"], entry["covered"])
    return dict(sorted(merged.items()))


def compare_baseline(
    current: dict[str, dict],
    baseline: dict[str, dict],
    *,
    metadata: tuple[str, ...] = (),
    allow_new_cells: bool = False,
) -> list[str]:
    """Compare a merged cell map with its baseline.

    Reports coverage regressions, metadata drift, cells missing from the
    baseline and baseline cells that disappeared from the run.
    @param current Merged cell map from :func:`merge_cells`.
    @param baseline Checked-in baseline cell map.
    @param metadata Fields that must not drift.
    @param allow_new_cells When true, cells absent from the baseline are accepted.
    @returns Human-readable violations; empty means the gate passes.
    """
    failures: list[str] = []
    for cell, data in current.items():
        if cell not in baseline:
            if not allow_new_cells:
                failures.append(f"{cell}: missing from baseline")
            continue
        before = baseline[cell]
        for field in metadata:
            if str(before.get(field) or "") != str(data.get(field) or ""):
                failures.append(f"{cell}.{field}: {before.get(field)!r} -> {data.get(field)!r}")
        now = int(data.get("covered") or 0)
        was = int(before.get("covered") or 0)
        if now < was:
            failures.append(f"{cell}: {was} -> {now} (-{was - now})")
    for cell in baseline:
        if cell not in current:
            failures.append(f"{cell}: disappeared from the matrix run")
    return failures


def write_baseline(
    path: Path,
    cells: dict[str, dict],
    *,
    metadata: tuple[str, ...] = (),
    envelope: bool = True,
) -> None:
    """Write ``cells`` as a schema-1 baseline file.

    @param path Destination JSON path.
    @param cells Cell map to persist.
    @param metadata Fields to keep on each cell (plus ``covered``).
    @param envelope When true wrap in ``{"schema": 1, "cells": ...}``; when false
        write the bare cell map (the legacy FSM baseline shape).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        cell: {field: data[field] for field in (*metadata, "covered")}
        for cell, data in cells.items()
    }
    payload = {"schema": SCHEMA, "cells": body} if envelope else body
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def read_baseline(path: Path, *, envelope: bool = True) -> dict[str, dict]:
    """Read a baseline written by :func:`write_baseline`.

    @param path Baseline JSON path.
    @param envelope Whether the file wraps cells in a schema envelope.
    @returns The cell map.
    """
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not envelope:
        return payload
    if payload.get("schema") != SCHEMA:
        raise ValueError("unsupported baseline schema")
    cells = payload.get("cells") or {}
    if not isinstance(cells, dict):
        raise ValueError("baseline.cells is not an object")
    return cells


def run_gate(
    *,
    name: str,
    gate_label: str,
    baseline_path: Path,
    output_dir: Path,
    collection_key: str,
    metadata: tuple[str, ...] = (),
    covered_mode: CoveredMode = "count",
    allow_new_cells: bool = False,
    envelope: bool = True,
    extra_rules,
    argv: list[str] | None = None,
) -> int:
    """Run the standard --update / bootstrap / enforce lifecycle for a gate.

    @param name Short gate name for log lines.
    @param gate_label Human label used in failure output (e.g. ``FSM coverage``).
    @param baseline_path Checked-in baseline JSON.
    @param output_dir Shard directory.
    @param collection_key Top-level shard key holding the cell map.
    @param metadata Immutable identity fields.
    @param covered_mode ``flag`` or ``count`` merge semantics.
    @param allow_new_cells Whether unregistered cells pass the compare step.
    @param envelope Baseline file envelope flag.
    @param extra_rules Callable ``(current, baseline) -> list[str]`` returning
        domain-specific violations; invoked after the generic comparison.
    @param argv CLI args (defaults to ``sys.argv[1:]``).
    @returns Process exit code (0 pass, 1 fail).
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(baseline_path)
    output_dir = Path(output_dir)
    try:
        shards = load_shards(output_dir, collection_key=collection_key)
        current = merge_cells(
            shards, key=collection_key, metadata=metadata, covered_mode=covered_mode
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"{gate_label} ratchet FAILED — no usable shards: {exc}", file=sys.stderr)
        return 1

    if "--update" in argv:
        write_baseline(baseline_path, current, metadata=metadata, envelope=envelope)
        print(f"{gate_label} ratchet: baseline updated ({len(current)} cells)")
        return 0

    if not baseline_path.is_file():
        write_baseline(baseline_path, current, metadata=metadata, envelope=envelope)
        print(f"{gate_label} ratchet: baseline initialised ({len(current)} cells)")
        return 0

    try:
        baseline = read_baseline(baseline_path, envelope=envelope)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"{gate_label} ratchet FAILED — malformed baseline: {exc}", file=sys.stderr)
        return 1

    failures = compare_baseline(
        current, baseline, metadata=metadata, allow_new_cells=allow_new_cells
    )
    if extra_rules is not None:
        failures.extend(extra_rules(current, baseline))
    if failures:
        print(f"{gate_label} ratchet FAILED — coverage may only increase:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        print(
            f"Add or fix the {name} tests; do not update the baseline unless the "
            f"coverage increase is intentional: python scripts/checks/check_{name}.py --update",
            file=sys.stderr,
        )
        return 1
    print(f"{gate_label} ratchet: OK ({len(current)} cells)")
    return 0
