"""Structural DAG limits for full steps-list replacement.

``validate_steps_list`` already rejects malformed references and cycles. These
tests pin the two resource guards added on top: a step may not fan in more
than 10 prerequisites, and the longest prerequisite chain may not exceed 20
steps. A wide DAG stays legal; only unbounded fan-in or serialized depth is
refused.
"""

from __future__ import annotations

import pytest

from agent.tools.taskflow.tools._shared import _max_chain_depth, validate_steps_list

pytestmark = [pytest.mark.unit]


def _step(step_id: str, depends_on: tuple[str, ...] | list[str] = ()) -> dict:
    return {
        "step_id": step_id,
        "task": f"do {step_id}",
        "depends_on": list(depends_on),
        "status": "ready",
    }


def _chain(length: int) -> list[dict]:
    return [
        _step(f"s{index}", (f"s{index - 1}",) if index > 1 else ())
        for index in range(1, length + 1)
    ]


def test_indegree_within_limit():
    steps = [_step(f"dep-{index}") for index in range(10)]
    steps.append(_step("join", tuple(step["step_id"] for step in steps)))

    assert validate_steps_list(steps) is None


def test_indegree_exceeds_limit():
    steps = [_step(f"dep-{index}") for index in range(11)]
    steps.append(_step("join", tuple(step["step_id"] for step in steps)))

    error = validate_steps_list(steps)

    assert error is not None
    assert "has 11 dependencies" in error
    assert "max 10" in error
    assert "fan-in" in error
    assert "INDEGREE_TOO_WIDE" in error
    assert "in-degree too wide" in error


def test_chain_depth_within_limit():
    steps = _chain(20)

    assert _max_chain_depth(steps) == 20
    assert validate_steps_list(steps) is None


def test_chain_depth_exceeds_limit():
    steps = _chain(21)

    error = validate_steps_list(steps)

    assert error is not None
    assert "chain depth 21" in error
    assert "max 20" in error
    assert "Parallelize" in error
    assert "DEPTH_TOO_DEEP" in error
    assert "depth too deep" in error


def test_chain_depth_wide_dag():
    steps = [_step(f"parallel-{index}") for index in range(10)]

    assert _max_chain_depth(steps) == 1
    assert validate_steps_list(steps) is None


def test_chain_depth_diamond():
    steps = [
        _step("a"),
        _step("b", ("a",)),
        _step("c", ("a",)),
        _step("d", ("b", "c")),
    ]

    assert _max_chain_depth(steps) == 3
    assert validate_steps_list(steps) is None


def test_indegree_zero():
    steps = [_step("solo")]

    assert all(step["depends_on"] == [] for step in steps)
    assert validate_steps_list(steps) is None


def test_chain_depth_single_step():
    steps = [_step("only")]

    assert _max_chain_depth(steps) == 1
    assert validate_steps_list(steps) is None
