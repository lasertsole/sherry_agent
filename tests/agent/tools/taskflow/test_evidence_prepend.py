"""TaskFlow injects the step's evidence contract into the child task."""

from __future__ import annotations

from typing import Any, cast

import pytest

from agent.tools.taskflow.tools._evidence_prepend import (
    evidence_chain_from_step,
    prepend_evidence_chain,
)

pytestmark = [pytest.mark.unit]


def test_empty_inputs_leave_the_task_unchanged():
    assert prepend_evidence_chain("do the work", None, None) == "do the work"
    assert prepend_evidence_chain("do the work", [], []) == "do the work"


def test_chain_and_boundary_are_appended_in_order():
    chain = [
        {
            "id": "fetch-spec",
            "type": "data_source",
            "target": "https://example.com/spec",
            "description": "read the upstream spec",
            "expected_output": "a written summary",
            "depends_on": None,
        },
        {
            "id": "apply-patch",
            "type": "file_modification",
            "target": "src/app.py",
            "description": "",
            "expected_output": "",
            "depends_on": "fetch-spec",
        },
        {
            "id": "verify",
            "type": "verification",
            "target": "pytest -q",
            "depends_on": "apply-patch",
        },
    ]

    text = prepend_evidence_chain("do the work", chain, ["src/", "tests/"])

    assert text.startswith("do the work\n## Expected Evidence Chain")
    assert "1. [fetch-spec] read the upstream spec" in text
    assert "   type: data_source" in text
    assert "   target: https://example.com/spec" in text
    assert "   expected output: a written summary" in text
    assert "2. [apply-patch] src/app.py" in text
    assert "   depends on: fetch-spec (complete this first)" in text
    assert "3. [verify] pytest -q" in text
    boundary = text.index("## Modification Boundary")
    assert boundary > text.index("## Expected Evidence Chain")
    assert "  - src/" in text and "  - tests/" in text
    assert "Any modification outside this boundary will be flagged." in text


def test_boundary_only_emits_no_chain_nodes():
    text = prepend_evidence_chain("do the work", None, ["src/app.py"])

    assert "## Modification Boundary" in text
    assert "  - src/app.py" in text
    assert "1. [" not in text


def test_non_dict_chain_nodes_are_ignored():
    bad_chain = cast(Any, ["bad node", {"id": "ok", "target": "x"}])
    text = prepend_evidence_chain("do the work", bad_chain, None)

    assert "bad node" not in text
    assert "[ok]" in text


class TestEvidenceChainFromStep:
    def test_extracts_and_cleans_both_fields(self):
        step = {
            "expected_evidence_chain": [
                {"id": "n1", "type": "verification", "target": "pytest -q"},
                "not a node",
            ],
            "allowed_paths": [" src/ ", "", "  "],
        }

        chain, allowed = evidence_chain_from_step(step)

        assert chain == [{"id": "n1", "type": "verification", "target": "pytest -q"}]
        assert allowed == ["src/"]

    def test_empty_or_missing_step_returns_none(self):
        assert evidence_chain_from_step(None) == (None, None)
        assert evidence_chain_from_step({}) == (None, None)
        assert evidence_chain_from_step({"expected_evidence_chain": [], "allowed_paths": []}) == (
            None,
            None,
        )
