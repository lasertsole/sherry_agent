"""Persistent cross-session board task queue and dispatcher."""

from .scope import BoardScope
from .workflow import BoardColumn, BoardError, BoardTransitionError, validate_transition

__all__ = [
    "BoardColumn",
    "BoardError",
    "BoardScope",
    "BoardTransitionError",
    "validate_transition",
]
