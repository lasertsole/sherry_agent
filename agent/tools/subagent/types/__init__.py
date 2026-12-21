"""Types sub-package: all data models and enum definitions for the subagent system."""

from .registry import (
    ExecutionStatus,
    DeliveryStatus,
    RunOutcomeStatus,
    RunOutcome,
    ExecutionState,
    CompletionState,
    CompletionDeliveryState,
    SubagentRunRecord,
)
from .lifecycle import LifecycleEndedReason, LifecycleEndedOutcome
from .delivery import DeliveryContext
from .capability import SubagentSessionRole, ControlScope
from .functional_role import (
    ROLE_MIGRATION,
    SPAWN_ALLOWED_CHILD_ROLES,
    FunctionalRole,
    migrate_role_name,
)

__all__ = [
    "ExecutionStatus",
    "DeliveryStatus",
    "RunOutcomeStatus",
    "RunOutcome",
    "ExecutionState",
    "CompletionState",
    "CompletionDeliveryState",
    "SubagentRunRecord",
    "LifecycleEndedReason",
    "LifecycleEndedOutcome",
    "DeliveryContext",
    "SubagentSessionRole",
    "ControlScope",
    "FunctionalRole",
    "ROLE_MIGRATION",
    "SPAWN_ALLOWED_CHILD_ROLES",
    "migrate_role_name",
]
