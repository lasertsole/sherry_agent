"""Structured-output parsing tolerates prose/fences while enforcing the schema."""

from __future__ import annotations

import pytest

from agent.tools.subagent.structured_output import (
    build_structured_output_prompt,
    parse_structured_output,
    validate_structured_output,
)

pytestmark = [pytest.mark.unit]

_SCHEMA = {
    "type": "object",
    "properties": {
        "current_branch": {"type": "string"},
        "repo_clean": {"type": "boolean"},
    },
    "required": ["current_branch", "repo_clean"],
    "additionalProperties": False,
}


def test_raw_json_is_accepted():
    ok, err = validate_structured_output('{"current_branch": "main", "repo_clean": true}', _SCHEMA)
    assert ok is True
    assert err is None


def test_prose_plus_fenced_json_is_accepted():
    text = (
        "I have everything needed. Here is the report.\n\n"
        '```json\n{"current_branch": "main", "repo_clean": true}\n```'
    )
    parsed, err = parse_structured_output(text, _SCHEMA)
    assert err is None
    assert parsed == {"current_branch": "main", "repo_clean": True}


def test_embedded_json_in_prose_is_accepted():
    text = 'Report: {"current_branch": "dev", "repo_clean": false} -- done.'
    parsed, err = parse_structured_output(text, _SCHEMA)
    assert err is None
    assert parsed == {"current_branch": "dev", "repo_clean": False}


def test_fenced_json_that_violates_the_schema_is_still_rejected():
    text = 'Here:\n```json\n{"current_branch": "main"}\n```'
    ok, err = validate_structured_output(text, _SCHEMA)
    assert ok is False
    assert err and "repo_clean" in err


def test_plain_prose_is_rejected():
    ok, err = validate_structured_output("I inspected the repo and all looks good.", _SCHEMA)
    assert ok is False
    assert err and "not valid JSON" in err


def test_prompt_demands_raw_json_without_fences():
    prompt = build_structured_output_prompt(_SCHEMA)
    assert "ONLY the raw JSON" in prompt
    assert "code fences" in prompt
