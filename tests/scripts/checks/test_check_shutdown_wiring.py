"""Tests for the shutdown wiring CI gate (code-quality audit 1.1)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "checks"))

from check_shutdown_wiring import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    CLEANUP_FUNCTION,
    REQUIRED_SEAMS,
    find_unwired_seams,
)

pytestmark = pytest.mark.unit


def test_real_cleanup_wires_every_required_seam() -> None:
    from check_shutdown_wiring import CLEANUP_MODULE  # pyright: ignore[reportMissingImports]

    source = CLEANUP_MODULE.read_text(encoding="utf-8")
    assert find_unwired_seams(source) == []


def test_missing_cleanup_function_is_reported() -> None:
    unwired = find_unwired_seams("def something_else() -> None:\n    pass\n")
    assert unwired == [f"{CLEANUP_FUNCTION}() missing from shutdown module"]


def test_unwired_seam_is_flagged() -> None:
    source = (
        f"def {CLEANUP_FUNCTION}() -> None:\n"
        "    from agent.tools.subagent.events import stop_bridge\n"
        "    stop_bridge()\n"
    )
    unwired = find_unwired_seams(
        source,
        required={
            "stop_bridge": "agent.tools.subagent.events",
            "shutdown_sweeper_blocking": "agent.tools.subagent.registry",
        },
    )
    assert len(unwired) == 1
    assert "shutdown_sweeper_blocking" in unwired[0]


def test_import_alone_does_not_count_as_wiring() -> None:
    source = (
        f"def {CLEANUP_FUNCTION}() -> None:\n"
        "    from agent.tools.subagent.registry import shutdown_sweeper_blocking\n"
    )
    unwired = find_unwired_seams(
        source, required={"shutdown_sweeper_blocking": "agent.tools.subagent.registry"}
    )
    assert len(unwired) == 1


def test_required_seams_are_nonempty() -> None:
    assert set(REQUIRED_SEAMS) >= {
        "_cancel_inflight_turns",
        "stop_bridge",
        "shutdown_sweeper_blocking",
    }
