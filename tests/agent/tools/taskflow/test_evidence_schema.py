"""Schema validation for the TaskFlow evidence contract on steps."""

from __future__ import annotations

import pytest

from agent.tools.taskflow.tools._shared import new_step, validate_steps_list

pytestmark = [pytest.mark.unit]

_CHAIN = [
    {
        "id": "fetch",
        "type": "data_source",
        "target": "https://example.com/spec",
        "depends_on": None,
    },
    {
        "id": "patch",
        "type": "file_modification",
        "target": "src/app.py",
        "depends_on": "fetch",
    },
    {"id": "verify", "type": "verification", "target": "pytest -q", "depends_on": "patch"},
]


def _steps(**extra):
    step = new_step(
        "s1",
        "do the work",
        expected_evidence_chain=_CHAIN,
        allowed_paths=["src/", "tests/test_app.py"],
        **extra,
    )
    return [step]


def test_a_valid_chain_and_boundary_pass_validation():
    assert validate_steps_list(_steps()) is None


def test_new_step_accepts_evidence_fields_and_drops_none():
    step = new_step(
        "s1",
        "do the work",
        expected_evidence_chain=_CHAIN,
        allowed_paths=["src/"],
    )
    assert step["expected_evidence_chain"] == _CHAIN
    assert step["allowed_paths"] == ["src/"]

    plain = new_step("s1", "do the work")
    assert "expected_evidence_chain" not in plain
    assert "allowed_paths" not in plain


@pytest.mark.parametrize(
    ("chain", "message"),
    [
        ("not a list", "expected_evidence_chain must be a list"),
        (["not an object"], "must be an object"),
        ([{"type": "verification", "target": "pytest -q"}], ".id is required"),
        (
            [
                {"id": "x", "type": "verification", "target": "pytest -q"},
                {"id": "x", "type": "verification", "target": "ruff ."},
            ],
            "duplicate evidence-chain id 'x'",
        ),
        ([{"id": "x", "type": "unknown", "target": "x"}], "has invalid type 'unknown'"),
        ([{"id": "x", "type": "verification"}], "target is required"),
        (
            [{"id": "x", "type": "verification", "target": "pytest -q", "depends_on": "ghost"}],
            "depends_on unknown id 'ghost'",
        ),
    ],
)
def test_invalid_chain_nodes_are_rejected(chain, message):
    step = new_step("s1", "do the work")
    step["expected_evidence_chain"] = chain

    error = validate_steps_list([step])

    assert error is not None
    assert message in error, error


@pytest.mark.parametrize(
    ("allowed", "message"),
    [
        ("src/", "allowed_paths must be a list"),
        (["src/", ""], "invalid allowed_paths entry"),
        ([123], "invalid allowed_paths entry"),
    ],
)
def test_invalid_allowed_paths_are_rejected(allowed, message):
    step = new_step("s1", "do the work", allowed_paths=allowed)

    error = validate_steps_list([step])

    assert error is not None
    assert message in error, error
