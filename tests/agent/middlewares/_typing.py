"""Typed bridges for middleware tests that drive hooks with loose harness values.

The middleware hook signatures are strict (``AgentState``, ``Runtime``, ...),
while the test harnesses intentionally pass partial dicts, ``None`` runtimes
and duck-typed stubs.  These identity helpers mark those deliberate boundaries
so the rest of the test bodies stay type-checked.
"""

from typing import Any, cast

from langchain.agents.middleware import AgentState
from langgraph.runtime import Runtime


def as_state(value: Any) -> AgentState[Any]:
    """A partial test state dict where the hook expects a full ``AgentState``."""
    return cast("AgentState[Any]", value)


def as_runtime(value: Any = None) -> Runtime[Any]:
    """Hook tests pass ``None`` where the signature expects a ``Runtime``."""
    return cast("Runtime[Any]", value)


def as_any(value: Any) -> Any:
    """A duck-typed test double whose declared type rejects the harness value."""
    return value
