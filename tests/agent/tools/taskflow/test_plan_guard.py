"""Pure plan guard helpers: transitive reduction and constraint validation."""

from __future__ import annotations

import pytest

from agent.tools.taskflow.tools._plan_guard import (
    reduce_transitive_deps,
    validate_plan_against_constraints,
)
from agent.tools.taskflow.tools._shared import compute_chains

pytestmark = [pytest.mark.unit]


def _step(step_id: str, task: str = "implement", deps: list[str] | None = None, **extra):
    return {"step_id": step_id, "task": task, "depends_on": deps or [], **extra}


def test_reduce_transitive_deps_restores_linear_chain():
    steps = [
        _step("step-1"),
        _step("step-2", deps=["step-1"]),
        _step("step-3", deps=["step-1", "step-2"]),
    ]

    reduce_transitive_deps(steps)

    assert steps[2]["depends_on"] == ["step-2"]
    chains = compute_chains(steps)
    assert chains["step-1"][0] == chains["step-2"][0] == chains["step-3"][0]
    assert [chains[s][1] for s in ("step-1", "step-2", "step-3")] == [
        "head",
        "intermediate",
        "tail",
    ]


def test_reduce_transitive_deps_preserves_true_diamond():
    steps = [
        _step("a"),
        _step("b", deps=["a"]),
        _step("c", deps=["a"]),
        _step("d", deps=["b", "c"]),
    ]

    reduce_transitive_deps(steps)

    assert steps[1]["depends_on"] == ["a"]
    assert steps[2]["depends_on"] == ["a"]
    assert steps[3]["depends_on"] == ["b", "c"]


def test_reduce_transitive_deps_respects_target_ids_and_external_ancestors():
    steps = [
        _step("done"),
        _step("new-1", deps=["done"]),
        _step("new-2", deps=["done", "new-1"]),
    ]

    reduce_transitive_deps(steps, target_ids={"new-2"})

    assert steps[1]["depends_on"] == ["done"]
    assert steps[2]["depends_on"] == ["new-1"]


def test_validate_rejects_commit_and_test_writes_under_hard_constraints():
    constraints = ["Do not modify test files and do not run `git commit`."]
    steps = [
        _step("commit", task="Run git commit and push the branch"),
        _step(
            "tests",
            task="Add tests for the parser",
            allowed_paths=["src/parser.py"],
        ),
        _step(
            "test-path",
            task="Implement helper",
            allowed_paths=["tests/test_parser.py"],
        ),
    ]

    violations = validate_plan_against_constraints(steps, constraints)

    assert any("commit" in item and "commit" in item.lower() for item in violations)
    assert any("tests" in item and "write" in item for item in violations)
    assert any("test_parser.py" in item for item in violations)


def test_validate_allows_plans_restating_negative_constraints():
    constraints = ["Do not modify test files and do not run `git commit`."]
    steps = [
        _step(
            "setup",
            task="Create a new branch. Do not run `git commit`.",
            allowed_paths=["src/parser.py"],
        ),
        _step(
            "implement",
            task="Implement the parser. Do not modify test files.",
            deps=["setup"],
            allowed_paths=["src/parser.py"],
        ),
        _step(
            "verify",
            task=(
                "Run final verification without modifying any test files and without "
                "running `git commit`. Leave changes uncommitted."
            ),
            deps=["implement"],
        ),
    ]

    assert validate_plan_against_constraints(steps, constraints) == []


def test_validate_rejects_overlapping_paths_on_independent_branches():
    steps = [
        _step("a", allowed_paths=["src/shared.py"]),
        _step("b", allowed_paths=["src/shared.py"]),
        _step("c", task="verify", deps=["a", "b"], allowed_paths=["src/shared.py"]),
    ]

    violations = validate_plan_against_constraints(steps, [])

    assert len(violations) == 1
    assert "'a'" in violations[0] and "'b'" in violations[0]


def test_validate_allows_linear_shared_path():
    steps = [
        _step("a", allowed_paths=["src/shared.py"]),
        _step("b", deps=["a"], allowed_paths=["src/shared.py"]),
    ]

    assert validate_plan_against_constraints(steps, []) == []


def test_validate_rejects_single_file_over_split_in_multiple_chains():
    steps = [
        _step("a", task="Implement part one", allowed_paths=["src/parser.py"]),
        _step("b", task="Implement part two", allowed_paths=["src/parser.py"]),
        _step("c", task="Implement part three", allowed_paths=["src/parser.py"]),
    ]

    violations = validate_plan_against_constraints(steps, [])

    assert any("single-file" in item and "src/parser.py" in item for item in violations)


def test_validate_allows_single_file_linear_or_two_steps():
    two = [
        _step("a", task="Implement part one", allowed_paths=["src/parser.py"]),
        _step(
            "b",
            task="Implement part two",
            deps=["a"],
            allowed_paths=["src/parser.py"],
        ),
    ]
    assert validate_plan_against_constraints(two, []) == []

    independent_different_files = [
        _step("a", task="Implement part one", allowed_paths=["src/a.py"]),
        _step("b", task="Implement part two", allowed_paths=["src/b.py"]),
    ]
    assert validate_plan_against_constraints(independent_different_files, []) == []

    linear = [
        _step("a", task="Implement part one", allowed_paths=["src/parser.py"]),
        _step("b", task="Implement part two", deps=["a"], allowed_paths=["src/parser.py"]),
        _step("c", task="Implement part three", deps=["b"], allowed_paths=["src/parser.py"]),
    ]
    assert validate_plan_against_constraints(linear, []) == []
