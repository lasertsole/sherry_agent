"""Handoff/result merged schema injection for subagent structured output."""

from __future__ import annotations

import pytest

from agent.tools.subagent.handoff_schema import (
    MERGED_SCHEMA,
    extract_handoff_from_parsed,
    inject_handoff_and_result_into_schema,
)

pytestmark = [pytest.mark.unit]


def test_none_schema_returns_the_unified_merged_schema() -> None:
    merged = inject_handoff_and_result_into_schema(None)

    assert merged == MERGED_SCHEMA
    assert merged["required"] == ["status", "summary", "handoff"]
    assert "handoff" in merged["properties"]
    assert merged["properties"]["handoff"]["properties"]["task_understanding"]


def test_business_schema_gets_handoff_and_result_fields_without_overwriting() -> None:
    schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "summary": {"type": "string", "description": "business summary"},
        },
        "required": ["count"],
        "additionalProperties": False,
    }

    merged = inject_handoff_and_result_into_schema(schema)

    assert merged is not schema
    assert schema["properties"].keys() == {"count", "summary"}
    props = merged["properties"]
    assert props["count"] == {"type": "integer"}
    assert props["summary"]["description"] == "business summary"
    assert "handoff" in props
    assert "status" in props
    assert "required" in merged and "handoff" in merged["required"]
    assert "status" in merged["required"]
    assert "count" in merged["required"]


def test_non_object_schema_falls_back_to_merged_schema() -> None:
    assert inject_handoff_and_result_into_schema({"type": "array"}) == MERGED_SCHEMA


def test_extract_handoff_from_parsed_pops_the_sub_object() -> None:
    parsed = {"count": 2, "handoff": {"task_understanding": "u"}, "status": "completed"}

    handoff = extract_handoff_from_parsed(parsed)

    assert handoff == {"task_understanding": "u"}
    assert parsed == {"count": 2, "status": "completed"}
    assert extract_handoff_from_parsed({"count": 2}) is None
