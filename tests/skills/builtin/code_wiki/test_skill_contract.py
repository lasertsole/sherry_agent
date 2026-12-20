"""Regression guard for the code_wiki SKILL.md prose contract."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

SKILL = Path(__file__).resolve().parents[4] / "skills" / "builtin" / "code_wiki" / "SKILL.md"


def test_skill_contract_keeps_the_prose_schema_and_verification() -> None:
    content = SKILL.read_text(encoding="utf-8")

    for field in (
        "**Purpose**",
        "**Entry points**",
        "**Mechanism**",
        "**Pitfalls**",
        "**Related**",
        "`source:file:line`",
        "200 lines",
        "check_wiki_verify.py",
        "check_mermaid.py",
    ):
        assert field in content, field
