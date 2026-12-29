"""Engine options and shared part base (prototype ``src/core/part.ts``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from superagent.core.ports import (
    Assessor,
    DomainEvent,
    EffectPort,
    Executor,
    OutboxPort,
    PolicyPort,
    Repositories,
    SourceScope,
)
from superagent.core.model import Trigger

if TYPE_CHECKING:
    # Type-only back-reference: `Engine` imports these parts, so a runtime
    # import here would close a cycle. Deferred annotations keep the runtime
    # graph acyclic while giving `self.engine` its concrete type.
    from superagent.core.engine import Engine


@dataclass
class EngineOptions:
    """Everything the Engine needs from its host."""

    repo: Repositories
    policy_get: Callable[[], PolicyPort]
    scope: SourceScope
    assessor: Assessor
    executor: Executor
    outbox: OutboxPort
    effects: EffectPort
    prepare_ticket: Callable[[Trigger, Any], dict[str, Any]]
    now: Callable[[], str] | None = None
    emit: Callable[[DomainEvent], None] | None = None


class EnginePart:
    """Base class for the five one-way-dependent Engine parts.

    ``engine`` is a back-reference to the owning facade, shared by all parts;
    the concrete type is bound only under ``TYPE_CHECKING`` to keep the import
    graph one-way.
    """

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
