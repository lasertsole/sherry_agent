"""Semantic failure-recovery coverage recorder (backend + frontend shards).

Tests drive a real recovery path, then call :meth:`RecoveryRecorder.cover` with
the matrix cell they exercised. A session-scoped fixture writes one JSON shard
per pytest process; the frontend helper writes the same shape from Vitest. The
ratchet gate (``scripts/checks/check_recovery_coverage.py``) merges shards and
compares them with the checked-in baseline: coverage may only increase.

Cell ids are stable, namespaced strings, e.g.
``backend.process.kill9_mid_turn_resume`` or
``frontend.ws.auth_close_no_reconnect``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "recovery-coverage"

LAYERS = frozenset({"backend", "frontend"})


@dataclass
class _Cell:
    layer: str
    fault: str
    expected: str
    detail: dict[str, Any] = field(default_factory=dict)


class RecoveryRecorder:
    """Collect covered recovery cells and write a JSON shard."""

    def __init__(self) -> None:
        self._cells: dict[str, _Cell] = {}

    def cover(
        self,
        cell: str,
        *,
        layer: str,
        fault: str,
        expected: str,
        **detail: Any,
    ) -> None:
        """Record one exercised matrix cell (metadata is pinned, not free-form)."""
        cell_id = str(cell or "").strip()
        if not cell_id:
            raise ValueError("recovery cell id must be non-empty")
        layer_value = str(layer or "").strip()
        if layer_value not in LAYERS:
            raise ValueError(f"unsupported recovery layer {layer_value!r}")
        existing = self._cells.get(cell_id)
        entry = _Cell(
            layer=layer_value,
            fault=str(fault or ""),
            expected=str(expected or ""),
            detail={str(key): value for key, value in detail.items()},
        )
        if existing is not None:
            if (existing.layer, existing.fault, existing.expected) != (
                entry.layer,
                entry.fault,
                entry.expected,
            ):
                raise ValueError(f"recovery cell {cell_id!r} was recorded with different metadata")
            return
        self._cells[cell_id] = entry

    def covered(self) -> dict[str, dict[str, Any]]:
        """The recorded cells in shard shape."""
        return {
            cell: {
                "layer": entry.layer,
                "fault": entry.fault,
                "expected": entry.expected,
                "covered": 1,
                "detail": entry.detail,
            }
            for cell, entry in sorted(self._cells.items())
        }

    def as_json(self, *, side: str = "backend", shard: str | None = None) -> dict[str, Any]:
        suffix = shard or f"pid-{os.getpid()}"
        return {
            "schema": 1,
            "side": side,
            "shard": suffix,
            "cells": self.covered(),
        }

    def write_shard(
        self,
        *,
        side: str = "backend",
        output_dir: Path | None = None,
        shard: str | None = None,
    ) -> Path | None:
        """Write one shard; ``None`` when no cell was recorded."""
        if not self._cells:
            return None
        target_dir = Path(
            output_dir or os.environ.get("RECOVERY_COVERAGE_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        suffix = shard or f"pid-{os.getpid()}"
        target = target_dir / f"{side}-{suffix}.json"
        target.write_text(
            json.dumps(self.as_json(side=side, shard=suffix), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return target


__all__ = ["DEFAULT_OUTPUT_DIR", "LAYERS", "RecoveryRecorder"]
