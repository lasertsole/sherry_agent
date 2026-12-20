"""Structured-output helpers shared by spawn, TaskFlow, and LDW leaf paths.

These pure JSON-Schema utilities used to live in ``swarm/collector.py`` but
have no dependency on the swarm scheduler (which was dead code: no production
caller ever supplied a non-None ``swarm_group_id``).
"""

from __future__ import annotations

import json
from typing import Any


def build_structured_output_prompt(output_schema: dict | None) -> str:
    """Build a prompt suffix requiring the sub-agent to output JSON matching the schema."""
    if output_schema is None:
        return ""

    schema_str = json.dumps(output_schema, indent=2, ensure_ascii=False)
    return (
        "\n\nIMPORTANT: Your output must conform to the following JSON schema:\n"
        f"```json\n{schema_str}\n```\n"
        "Return your result as valid JSON matching this schema."
    )


def validate_structured_output(
    result_text: str | None, output_schema: dict | None
) -> tuple[bool, str | None]:
    """Validate that result_text parses as JSON and conforms to the given JSON schema."""
    if output_schema is None or result_text is None:
        return True, None

    try:
        parsed = json.loads(result_text)
    except json.JSONDecodeError as e:
        return False, f"Output is not valid JSON: {e}"

    return _validate_value_against_schema(parsed, output_schema, path="root")


def _validate_value_against_schema(value: Any, schema: dict, path: str) -> tuple[bool, str | None]:
    """Recursively validate a parsed value against a JSON Schema subset."""
    if not isinstance(schema, dict):
        return True, None

    schema_type = schema.get("type")

    if schema_type == "object" or ("properties" in schema):  # Treat bare properties as object type
        if not isinstance(value, dict):
            return False, f"{path}: expected object, got {type(value).__name__}"

        required = schema.get("required", [])
        for field_name in required:
            if field_name not in value:
                return False, f"{path}: missing required field '{field_name}'"

        properties = schema.get("properties", {})
        for field_name, field_schema in properties.items():
            if field_name in value:
                ok, err = _validate_value_against_schema(
                    value[field_name], field_schema, f"{path}.{field_name}"
                )
                if not ok:
                    return False, err

        additional = schema.get("additionalProperties")
        if additional is False:  # Only enforce when explicitly set to false
            extra = set(value.keys()) - set(properties.keys())
            if extra:
                return False, f"{path}: additional properties not allowed: {extra}"

        pattern_props = schema.get("patternProperties", {})
        for pattern, pat_schema in pattern_props.items():
            import re

            try:
                pat_re = re.compile(pattern)
            except re.error:
                continue
            for key in value:
                if pat_re.search(key):
                    ok, err = _validate_value_against_schema(
                        value[key], pat_schema, f"{path}.{key}"
                    )
                    if not ok:
                        return False, err

    elif schema_type == "array":
        if not isinstance(value, list):
            return False, f"{path}: expected array, got {type(value).__name__}"
        items_schema = schema.get("items")
        if items_schema:
            for i, item in enumerate(value):
                ok, err = _validate_value_against_schema(item, items_schema, f"{path}[{i}]")
                if not ok:
                    return False, err

    elif schema_type in ("string", "number", "integer", "boolean"):
        type_map = {
            "string": str,
            "number": (int, float),
            "integer": int,
            "boolean": bool,
        }
        python_type = type_map.get(schema_type)
        if python_type and not isinstance(value, python_type):
            return False, f"{path}: expected {schema_type}, got {type(value).__name__}"

    return True, None
