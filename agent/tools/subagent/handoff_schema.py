"""Inject handoff experience fields into a subagent response_format schema.

The child no longer writes a separate handoff JSON block plus prose summary:
its final answer is one JSON object containing both the business fields and
the layer's own handoff experience fields under ``handoff``.  The middleware
injects the merged schema into every child model call, so provider-enforced
structured output (level 0) can never drop the handoff.
"""

from __future__ import annotations

import copy

_HANDOFF_SCHEMA = {
    "type": "object",
    "properties": {
        "task_understanding": {"type": "string"},
        "discovered_hard_constraints": {"type": "array", "items": {"type": "string"}},
        "locked_decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "decision": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
        },
        "failed_branches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "branch": {"type": "string"},
                    "failure_reason": {"type": "string"},
                },
            },
        },
        "success_steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "step": {"type": "string"},
                    "tool": {"type": "string"},
                    "params": {"type": "string"},
                    "outcome": {"type": "string"},
                },
            },
        },
    },
    "additionalProperties": False,
}

_HANDOFF_FIELDS = (
    "task_understanding",
    "discovered_hard_constraints",
    "locked_decisions",
    "failed_branches",
    "success_steps",
)

#: Unified schema for steps without a business response_schema.
MERGED_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string"},
        "summary": {"type": "string"},
        "details": {"type": "array", "items": {"type": "string"}},
        "errors": {"type": "array", "items": {"type": "string"}},
        "next_steps": {"type": "array", "items": {"type": "string"}},
        "handoff": copy.deepcopy(_HANDOFF_SCHEMA),
    },
    "required": ["status", "summary", "handoff"],
    "additionalProperties": True,
}


def inject_handoff_and_result_into_schema(schema: dict | None) -> dict:
    """Clone *schema* and inject handoff + result fields without overwriting user fields."""
    if schema is None:
        return copy.deepcopy(MERGED_SCHEMA)
    if not isinstance(schema, dict) or schema.get("type") not in (None, "object"):
        return copy.deepcopy(MERGED_SCHEMA)

    modified = copy.deepcopy(schema)
    props = modified.setdefault("properties", {})
    if not isinstance(props, dict):
        return copy.deepcopy(MERGED_SCHEMA)

    if "handoff" not in props:
        props["handoff"] = copy.deepcopy(_HANDOFF_SCHEMA)
    for field, spec in MERGED_SCHEMA["properties"].items():
        if field != "handoff" and field not in props:
            props[field] = copy.deepcopy(spec)

    required = modified.get("required")
    if isinstance(required, list):
        for field in ("handoff", "status"):
            if field not in required:
                required.append(field)
    else:
        modified["required"] = ["status", "handoff"]
    return modified


def extract_handoff_from_parsed(parsed: dict) -> dict | None:
    """Pop the ``handoff`` sub-object from a parsed schema result."""
    if not isinstance(parsed, dict):
        return None
    handoff = parsed.pop("handoff", None)
    if not isinstance(handoff, dict):
        return None
    return handoff


__all__ = [
    "_HANDOFF_FIELDS",
    "_HANDOFF_SCHEMA",
    "MERGED_SCHEMA",
    "extract_handoff_from_parsed",
    "inject_handoff_and_result_into_schema",
]
