"""TaskFlow ``evidence_reconciliation`` Phase 2 (the absorbed goal judge).

The standalone ``goal_satisfaction`` gate (Gate E) was folded into Gate C as
Phase 2: it judges whether the collected step results satisfy the flow's goal,
grounded in Phase 1's ledger reconciliation. It runs a bounded read-only light
fork, so it is switchable and only runs for flows large enough that the
child-level CompletionJudge does not already cover the work.
"""

from typing import TypedDict


class EvidenceReconciliationConfig(TypedDict):
    """TaskFlow ``evidence_reconciliation`` Phase 2 (LLM goal judgment) tuneables."""

    #: Phase 2 master switch (the goal judgment is a model call).
    enabled: bool
    #: Characters of each step result handed to the judge (per result).
    max_result_chars: int
    #: Minimum flow size for Phase 2 to run. Below it the child-level
    #: CompletionJudge already covers the work; a second model verdict on one or
    #: two steps is the overlap between the gates.
    min_steps: int
    #: Iteration ceiling of the read-only light fork. This is the fork's only
    #: budget constraint; there is no separate wall-clock timeout.
    fork_max_turns: int


EVIDENCE_RECONCILIATION: EvidenceReconciliationConfig = {
    "enabled": True,
    "max_result_chars": 4000,
    "min_steps": 3,
    "fork_max_turns": 10,
}
