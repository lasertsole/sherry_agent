"""Structured-output helpers shared by spawn, TaskFlow, and LDW leaf paths.

These pure JSON-Schema utilities used to live in ``swarm/collector.py`` but
have no dependency on the swarm scheduler (which was dead code: no production
caller ever supplied a non-None ``swarm_group_id``).
"""

from __future__ import annotations

import json
import re
from typing import Any

#: A fenced Markdown code block; models sometimes wrap schema JSON in prose
#: plus a ```json fence even when JSON mode was requested.
_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)


def build_structured_output_prompt(output_schema: dict | None) -> str:
    """Build a prompt suffix requiring the sub-agent to output JSON matching the schema."""
    if output_schema is None:
        return ""

    schema_str = json.dumps(output_schema, indent=2, ensure_ascii=False)
    return (
        "\n\nIMPORTANT: Your output must conform to the following JSON schema:\n"
        f"```json\n{schema_str}\n```\n"
        "Return ONLY the raw JSON value matching this schema. "
        "Do not add prose before or after it, and do not wrap it in markdown code fences.\n"
        "The 'handoff' field is automatically added by the system — fill it with your experience."
    )


def _json_candidates(result_text: str) -> list[Any]:
    """Parse the full text, fenced blocks, then embedded JSON values in order."""
    parsed_values: list[Any] = []
    stripped = result_text.strip()
    if not stripped:
        return parsed_values
    try:
        parsed_values.append(json.loads(stripped))
        return parsed_values
    except json.JSONDecodeError:
        pass

    for block in _FENCED_BLOCK_RE.findall(result_text):
        block = block.strip()
        if not block:
            continue
        try:
            parsed_values.append(json.loads(block))
        except json.JSONDecodeError:
            continue

    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\[{]", result_text):
        try:
            value, _end = decoder.raw_decode(result_text, match.start())
        except json.JSONDecodeError:
            continue
        parsed_values.append(value)
    return parsed_values


def parse_structured_output(
    result_text: str | None, output_schema: dict | None
) -> tuple[Any | None, str | None]:
    """Extract and validate a schema-bound JSON value from a model's final text.

    The preferred shape is raw JSON. Models also sometimes return prose plus a
    fenced JSON block (or embed the object in surrounding commentary); those
    are accepted only when the extracted value actually satisfies the schema.
    Returns ``(parsed_value, None)`` on success and ``(None, error)`` otherwise.
    """
    if output_schema is None:
        return (json.loads(result_text), None) if result_text else (None, None)
    if result_text is None:
        return None, "no structured result to validate"

    candidates = _json_candidates(result_text)
    if not candidates:
        try:
            json.loads(result_text)
        except json.JSONDecodeError as e:
            return None, f"Output is not valid JSON: {e}"
        return None, "output is not valid JSON"

    first_schema_error: str | None = None
    for candidate in candidates:
        ok, err = _validate_value_against_schema(candidate, output_schema, path="root")
        if ok:
            return candidate, None
        if first_schema_error is None:
            first_schema_error = err
    return None, first_schema_error or "output does not satisfy the schema"


def validate_structured_output(
    result_text: str | None, output_schema: dict | None
) -> tuple[bool, str | None]:
    """Validate that result_text yields JSON conforming to the given JSON schema."""
    if output_schema is None or result_text is None:
        return True, None
    parsed, error = parse_structured_output(result_text, output_schema)
    if error is not None:
        return False, error
    if parsed is None:
        return False, "output is not valid JSON"
    return True, None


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
