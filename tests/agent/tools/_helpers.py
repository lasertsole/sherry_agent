"""Typed helpers for test-only access to runtime-only tool attributes.

LangChain's ``BaseTool`` annotation does not declare attributes that tool
factories attach at runtime (``.coroutine``, ``._core``).  These helpers keep
the access typed without scattering ``cast`` or ``pyright: ignore`` across
test files.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool


def tool_core(tool: BaseTool) -> Callable[..., Any]:
    """Return the internal ``_core`` callable attached to a tool instance."""
    return getattr(tool, "_core")


def loads_json(value: object) -> Any:
    """``json.loads`` with narrowing of the ``str | list`` union returned by tool cores."""
    assert isinstance(value, str), f"expected a JSON string, got {type(value).__name__}"
    return json.loads(value)


def meta(tool: BaseTool) -> dict[str, Any]:
    """Return a tool's metadata, asserting the runtime attribute is present."""
    m = tool.metadata
    assert m is not None, f"{tool.name} has no metadata"
    return m


def attr(obj: object, name: str) -> Any:
    """Access a runtime-only attribute that the static type does not declare."""
    return getattr(obj, name)


def json_schema(schema: Any) -> dict[str, Any]:
    """Return a JSON schema from a tool's ``args_schema`` of varying static types."""
    assert schema is not None
    if isinstance(schema, dict):
        return schema
    return schema.model_json_schema()


def not_none[T](value: T | None) -> T:
    """Assert a value is present and return it with a narrowed type."""
    assert value is not None
    return value
