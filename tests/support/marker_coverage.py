"""Marker-driven coverage recorders shared by the scenario/boundary gates.

Pytest calls :func:`record_from_mark` from a session-wide ``runtest_setup`` hook,
so individual tests only need a marker carrying a stable cell id — no fixture
injection and no manual recorder calls. Each recorder is a module-level
singleton (one per pytest process) and writes its own JSON shard at session end;
the split runner aggregates shards from every process in the gate script.

Property tests are marker-driven too, but pytest's ``property`` marker carries
no cell id. :func:`record_cell` is used by the conftest hook to derive a stable
``property.<module>.<test>`` cell from the node id, and the property recorder
writes into the same boundary shard directory so both feed one ratchet.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


class _Recorder:
    """Collect marker-covered cells and flush them as one shard."""

    def __init__(self, name: str, env_var: str, dirname: str) -> None:
        self.name = name
        self.env_var = env_var
        self.default_dir = REPO_ROOT / "temp" / dirname
        self._cells: dict[str, dict] = {}

    def record_cell(self, cell: str, nodeid: str, **metadata: str) -> None:
        """Record one covered cell with metadata.

        Multiple tests for the same cell union their nodeids and OR their
        ``covered`` flag. Metadata must agree across every recorder that saw
        the cell; the gate rejects conflicts.
        @param cell Stable cell id from the registry.
        @param nodeid The pytest node id that exercised the cell.
        @param metadata Registry fields such as ``category`` / ``layer``.
        """
        entry = self._cells.setdefault(cell, {"covered": 0, "nodeids": []})
        entry["covered"] = 1
        if nodeid not in entry["nodeids"]:
            entry["nodeids"].append(nodeid)
        for key, value in metadata.items():
            if key not in ("layer", "category", "kind", "expected", "fault"):
                continue
            text = str(value)
            if key in entry and entry[key] != text:
                raise ValueError(f"conflicting {key} for cell {cell}: {entry[key]!r} vs {text!r}")
            entry[key] = text

    def record_from_mark(self, mark, nodeid: str) -> None:
        """Record one marker's cell.

        ``mark.args[0]`` is the cell id; keyword args are stored as metadata.
        @param mark A pytest Mark object from ``get_closest_marker``.
        @param nodeid The pytest node id that exercised the cell.
        """
        if mark is None or not mark.args:
            return
        self.record_cell(str(mark.args[0]), nodeid, **mark.kwargs)

    def as_json(self) -> dict:
        """Return the shard payload."""
        return {
            "schema": 1,
            "side": "backend",
            "shard": f"{self.name}-{os.getpid()}",
            "cells": dict(sorted(self._cells.items())),
        }

    def write_shard(self) -> Path | None:
        """Write one shard; returns its path, or None when there are no cells."""
        if not self._cells:
            return None
        directory = Path(os.environ.get(self.env_var) or self.default_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.name}-{os.getpid()}.json"
        path.write_text(
            json.dumps(self.as_json(), indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return path

    def reset(self) -> None:
        """Clear recorded cells (used by unit tests)."""
        self._cells.clear()


SCENARIO_RECORDER = _Recorder("scenario", "SCENARIO_COVERAGE_OUTPUT_DIR", "scenario-coverage")
BOUNDARY_RECORDER = _Recorder("boundary", "BOUNDARY_COVERAGE_OUTPUT_DIR", "boundary-coverage")
COMBINATION_RECORDER = _Recorder(
    "combination", "COMBINATION_COVERAGE_OUTPUT_DIR", "combination-coverage"
)
# Property tests derive their cell from the node id, so they share the boundary
# shard directory with a distinct shard prefix.
PROPERTY_RECORDER = _Recorder("property", "BOUNDARY_COVERAGE_OUTPUT_DIR", "boundary-coverage")


def property_cell_id(nodeid: str) -> str:
    """Derive a stable ``property.<module>.<test>`` cell from a pytest node id."""
    path, _, test = nodeid.partition("::")
    stem = Path(path).with_suffix("").as_posix().replace("/", ".")
    suffix = test.replace("::", ".") if test else "test"
    return f"property.{stem}.{suffix}"
