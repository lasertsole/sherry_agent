"""Backward-compatible re-export shim for depth/concurrency limit helpers.

The implementations now live in :mod:`spawn.text_helpers` alongside the other
stateless spawn helpers; this module keeps the historical import path intact.
"""

from .text_helpers import (
    get_subagent_depth,
    validate_concurrent_children,
    validate_global_concurrent,
    validate_spawn_depth,
)

__all__ = [
    "get_subagent_depth",
    "validate_spawn_depth",
    "validate_concurrent_children",
    "validate_global_concurrent",
]
